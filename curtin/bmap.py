# This file is part of curtin. See LICENSE file for copyright and license info.

"""Write disk images using bmap block maps.

A bmap block map (bmaptool) lists the blocks of an image that contain
data. Writing only those blocks avoids transferring the image's holes
(large sparse disk images are mostly holes), and each listed range may
carry a checksum, so the copy is verified as it is written.

The image is read as a single forward stream (it is usually
compressed), so unlike bmaptool, which seeks in the image, the ranges
must be strictly ascending and must not overlap; a map that violates
this is refused rather than written out of order.

Ranges absent from the map are not written and are left unspecified on
the target (the bmap contract); call blkdiscard first if zeroed free
space is required.
"""

import hashlib
import os
import stat
import subprocess
from collections import namedtuple
from xml.etree import ElementTree

from curtin.log import LOG

# bmaptool refuses major versions it does not know; so do we.
SUPPORTED_MAJOR = 2
CHUNK = 1 << 20
COMPRESSION_SUFFIXES = ('.zst', '.gz', '.xz', '.bz2')


class BmapError(Exception):
    """The map itself is unusable. Raised before the target is opened,
    so the caller may fall back to writing the full image."""


class BmapWriteError(Exception):
    """Writing the image failed or the image does not match the map.
    The target has been modified and is in an unspecified state."""


Bmap = namedtuple(
    'Bmap', ['path', 'image_size', 'block_size', 'blocks_cnt',
             'mapped_cnt', 'cs_type', 'ranges'])


def stream_cmd(source_type):
    """Return the argv that decompresses an image of this curtin source
    type to stdout, or None when the type cannot be streamed this way
    (tar containers and unsupported types)."""
    return {
        'dd-zst': ['zstd', '-d', '-c'],
        'dd-gz': ['zcat'],
        'dd-xz': ['xzcat'],
        'dd-bz2': ['bzcat'],
        'dd-raw': ['cat'],
    }.get(source_type)


def find_bmap(image_path):
    """Return the path of the bmap accompanying image_path, or None.

    Like bmaptool, try "<image>.bmap" first and then the name with its
    compression suffix removed, so both pc.img.zst + pc.img.zst.bmap and
    the Yocto pair image.wic.bz2 + image.wic.bmap are found."""
    candidates = [image_path + '.bmap']
    base, ext = os.path.splitext(image_path)
    if ext in COMPRESSION_SUFFIXES:
        candidates.append(base + '.bmap')
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None


def _text(root, tag, bmap_path):
    elem = root.find(tag)
    if elem is None or elem.text is None:
        raise BmapError('bmap %s has no %s' % (bmap_path, tag))
    return elem.text.strip()


def _int(root, tag, bmap_path):
    value = _text(root, tag, bmap_path)
    try:
        return int(value)
    except ValueError:
        raise BmapError('bmap %s: %s is not an integer: %r'
                        % (bmap_path, tag, value))


def _new_hash(cs_type, bmap_path):
    try:
        digest = hashlib.new(cs_type)
    except ValueError:
        raise BmapError('bmap %s: unsupported checksum type %r'
                        % (bmap_path, cs_type))
    if digest.digest_size == 0:
        # variable-length (shake) digests have no fixed hexdigest()
        raise BmapError('bmap %s: unsupported checksum type %r'
                        % (bmap_path, cs_type))
    return digest


def _checksum_names(version, bmap_path):
    """Return (checksum_type, file_checksum_tag, range_checksum_attr)
    for a bmap format version, the same way bmaptool's BmapCopy does.
    checksum_type "tag" means the map names it in <ChecksumType>."""
    major, minor = version
    if major > SUPPORTED_MAJOR:
        raise BmapError('bmap %s: format version %d.%d is not supported'
                        % (bmap_path, major, minor))
    if major == 2 or (major, minor) == (1, 4):
        return 'tag', 'BmapFileChecksum', 'chksum'
    if (major, minor) == (1, 3):
        return 'sha1', 'BmapFileSHA1', 'sha1'
    if major == 1 and minor < 3:
        # 1.0-1.2 predate checksums
        return None, None, None
    # fail closed instead of treating an unknown format as unchecked
    raise BmapError('bmap %s: format version %d.%d is not supported'
                    % (bmap_path, major, minor))


def _verify_map_checksum(raw, root, cs_type, file_tag, bmap_path):
    """Refuse a map that is not self-consistent.

    Without this a truncated or bit-flipped map can parse as a subset
    of ranges and the write "succeeds" with data silently missing. As
    in bmaptool, the checksum covers the whole file with the first
    occurrence of its own value replaced by ASCII zeroes."""
    expected = _text(root, file_tag, bmap_path)
    digest = _new_hash(cs_type, bmap_path)
    if len(expected) != digest.digest_size * 2:
        raise BmapError('bmap %s: %s has the wrong length for %s'
                        % (bmap_path, file_tag, cs_type))
    pos = raw.find(expected.encode('ascii', 'replace'))
    if pos < 0:
        raise BmapError('bmap %s: cannot locate %s' % (bmap_path, file_tag))
    digest.update(raw[:pos])
    digest.update(b'0' * len(expected))
    digest.update(raw[pos + len(expected):])
    if digest.hexdigest() != expected.lower():
        raise BmapError('bmap %s checksum mismatch: the map itself is '
                        'corrupt' % bmap_path)


def _parse_ranges(root, chk_attr, blocks_cnt, bmap_path):
    block_map = root.find('BlockMap')
    if block_map is None:
        raise BmapError('bmap %s has no BlockMap' % bmap_path)
    ranges = []
    next_free = 0
    for elem in block_map.findall('Range'):
        span = (elem.text or '').strip()
        try:
            parts = [int(x) for x in span.split('-', 1)]
        except ValueError:
            raise BmapError('bmap %s: bad range %r' % (bmap_path, span))
        first, last = parts[0], parts[-1]
        # the image is read as one forward stream: a range that starts
        # before the end of the previous one would be filled from the
        # wrong stream offset
        if first < next_free or last < first or last >= blocks_cnt:
            raise BmapError('bmap %s: range %r is out of order, overlaps, '
                            'is empty or lies beyond the %d-block image'
                            % (bmap_path, span, blocks_cnt))
        chksum = elem.get(chk_attr) if chk_attr else None
        ranges.append((first, last, chksum.lower() if chksum else None))
        next_free = last + 1
    return ranges


def parse(bmap_path):
    """Read, verify and validate a bmap file. Raises BmapError if the
    map is unreadable, corrupt, inconsistent or unsupported."""
    try:
        with open(bmap_path, 'rb') as fp:
            raw = fp.read()
        root = ElementTree.fromstring(raw)
    except (OSError, ElementTree.ParseError) as err:
        raise BmapError('cannot read bmap %s: %s' % (bmap_path, err))
    if root.tag != 'bmap':
        raise BmapError('%s is not a bmap file' % bmap_path)
    try:
        version = tuple(int(x) for x in
                        root.get('version', '').strip().split('.', 1))
        major, minor = version
    except ValueError:
        raise BmapError('bmap %s has no valid version' % bmap_path)

    cs_type, file_tag, chk_attr = _checksum_names(version, bmap_path)
    if cs_type == 'tag':
        cs_type = _text(root, 'ChecksumType', bmap_path).lower()
    if file_tag:
        _verify_map_checksum(raw, root, cs_type, file_tag, bmap_path)

    image_size = _int(root, 'ImageSize', bmap_path)
    block_size = _int(root, 'BlockSize', bmap_path)
    blocks_cnt = _int(root, 'BlocksCount', bmap_path)
    mapped_cnt = _int(root, 'MappedBlocksCount', bmap_path)
    if block_size <= 0 or image_size < 0:
        raise BmapError('bmap %s: bad BlockSize/ImageSize' % bmap_path)
    if blocks_cnt != (image_size + block_size - 1) // block_size:
        raise BmapError('bmap %s is inconsistent: %d blocks of %d bytes do '
                        'not cover %d bytes'
                        % (bmap_path, blocks_cnt, block_size, image_size))
    ranges = _parse_ranges(root, chk_attr, blocks_cnt, bmap_path)
    # the only integrity check a 1.0-1.2 map has, and a guard against
    # Range elements that were present but not understood
    listed = sum(last - first + 1 for first, last, _chksum in ranges)
    if listed != mapped_cnt:
        raise BmapError('bmap %s lists %d blocks but declares '
                        'MappedBlocksCount %d' % (bmap_path, listed,
                                                  mapped_cnt))
    return Bmap(bmap_path, image_size, block_size, blocks_cnt, mapped_cnt,
                cs_type, ranges)


def _write_all(fd, data, offset):
    view = memoryview(data)
    while view:
        try:
            written = os.pwrite(fd, view, offset)
        except OSError as err:
            raise BmapWriteError('error writing at offset %d: %s'
                                 % (offset, err))
        if written <= 0:
            raise BmapWriteError('short write at offset %d' % offset)
        view = view[written:]
        offset += written


def _read_exact(stream, count, what):
    """Read exactly count bytes, yielding chunks of at most CHUNK."""
    while count > 0:
        chunk = stream.read(min(count, CHUNK))
        if not chunk:
            raise BmapWriteError('image stream ended early (%s)' % what)
        count -= len(chunk)
        yield chunk


def _open_target(devnode, image_size):
    # no O_CREAT: a missing device node must fail, not silently become
    # a regular file under /dev
    try:
        fd = os.open(devnode, os.O_WRONLY | getattr(os, 'O_CLOEXEC', 0))
    except OSError as err:
        raise BmapWriteError('cannot open %s: %s' % (devnode, err))
    try:
        mode = os.fstat(fd).st_mode
        if stat.S_ISBLK(mode):
            size = os.lseek(fd, 0, os.SEEK_END)
            if size < image_size:
                raise BmapWriteError('image of %d bytes does not fit %s '
                                     '(%d bytes)'
                                     % (image_size, devnode, size))
        elif stat.S_ISREG(mode):
            # as bmaptool does: a regular file target gets the image size
            os.ftruncate(fd, image_size)
    except BaseException:
        os.close(fd)
        raise
    return fd


def write_image(image_path, bmap, devnode, decompress):
    """Write the mapped ranges of image_path to devnode.

    bmap is the result of parse(). decompress is the argv that writes
    the image to stdout (see stream_cmd). The ranges ascend (parse()
    guarantees it), so the stream and the device offset only move
    forward. Raises BmapWriteError; the target is then unspecified."""
    bs = bmap.block_size
    LOG.info('bmap %s: writing %d of %d blocks (%d bytes) in %d ranges '
             'from %s', bmap.path, bmap.mapped_cnt, bmap.blocks_cnt,
             bmap.mapped_cnt * bs, len(bmap.ranges), image_path)
    fd = _open_target(devnode, bmap.image_size)
    try:
        proc = subprocess.Popen(decompress + [image_path],
                                stdout=subprocess.PIPE)
    except OSError as err:
        os.close(fd)
        raise BmapWriteError('cannot run %s: %s' % (decompress[0], err))
    stream = proc.stdout
    consumed = 0
    try:
        for first, last, chksum in bmap.ranges:
            start = first * bs
            for chunk in _read_exact(stream, start - consumed, 'hole'):
                consumed += len(chunk)
            # the last block of the image may be partial
            want = min((last + 1) * bs, bmap.image_size) - start
            digest = hashlib.new(bmap.cs_type) if chksum else None
            offset = start
            for chunk in _read_exact(stream, want, 'data'):
                _write_all(fd, chunk, offset)
                if digest:
                    digest.update(chunk)
                offset += len(chunk)
                consumed += len(chunk)
            if digest and digest.hexdigest() != chksum:
                raise BmapWriteError('bmap range %d-%d checksum mismatch: '
                                     '%s and %s do not match'
                                     % (first, last, image_path, bmap.path))
        # drain and count the tail: a truncated image must not pass by
        # ending on a range boundary, nor a longer one go unnoticed
        while True:
            chunk = stream.read(CHUNK)
            if not chunk:
                break
            consumed += len(chunk)
        try:
            os.fsync(fd)
        except OSError as err:
            raise BmapWriteError('cannot sync %s: %s' % (devnode, err))
    finally:
        stream.close()
        returncode = proc.wait()
        os.close(fd)
    if returncode != 0:
        raise BmapWriteError('%s failed with exit code %d'
                             % (' '.join(decompress), returncode))
    if consumed != bmap.image_size:
        raise BmapWriteError('image stream is %d bytes, bmap %s declares %d'
                             % (consumed, bmap.path, bmap.image_size))
