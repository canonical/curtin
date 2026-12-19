# This file is part of curtin. See LICENSE file for copyright and license info.

import hashlib
import os

from curtin import bmap

from .helpers import CiTestCase

# bmaptool's own header comment mentions tag names in prose; keep it so
# the parser is exercised against real maps, not a simplified subset
HEADER_COMMENT = '''<!-- ... These blocks have to be copied to the target
     device: <MappedBlocksCount> blocks instead of <BlocksCount> blocks.
     -->
'''


def build_image(size, written):
    """Return image bytes of the given size, with written = {offset:
    bytes} laid on top of a zero-filled body."""
    image = bytearray(size)
    for offset, data in written.items():
        image[offset:offset + len(data)] = data
    return bytes(image)


def mapped_ranges(block_size, written):
    """Blocks overlapping any written byte, merged into (first, last)
    ranges -- the extents bmaptool would map."""
    blocks = set()
    for offset, data in written.items():
        blocks.update(range(offset // block_size,
                            (offset + len(data) - 1) // block_size + 1))
    ranges = []
    for block in sorted(blocks):
        if ranges and block == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], block)
        else:
            ranges.append((block, block))
    return ranges


def build_bmap(block_size, size, written, checksum_type='sha256',
               version='2.0', checksums=True, blocks_cnt=None,
               ranges=None, mapped_cnt=None):
    """Return (image bytes, bmap XML) in bmaptool's output format.
    ranges/mapped_cnt override the computed values to build bad maps
    that still carry a valid map checksum."""
    image = build_image(size, written)
    if blocks_cnt is None:
        blocks_cnt = (size + block_size - 1) // block_size
    if ranges is None:
        ranges = mapped_ranges(block_size, written)
    if mapped_cnt is None:
        mapped_cnt = sum(last - first + 1 for first, last in ranges)
    if version in ('1.0', '1.1', '1.2'):
        cs_type = file_tag = chk_attr = None
    elif version == '1.3':
        cs_type, file_tag, chk_attr = 'sha1', 'BmapFileSHA1', 'sha1'
    else:
        cs_type, file_tag, chk_attr = (checksum_type, 'BmapFileChecksum',
                                       'chksum')
    cs_len = hashlib.new(cs_type).digest_size * 2 if cs_type else 0

    lines = ['<?xml version="1.0" ?>', HEADER_COMMENT,
             '<bmap version="%s">' % version,
             '    <ImageSize> %d </ImageSize>' % size,
             '    <BlockSize> %d </BlockSize>' % block_size,
             '    <BlocksCount> %d </BlocksCount>' % blocks_cnt,
             '    <MappedBlocksCount> %d    </MappedBlocksCount>'
             % mapped_cnt]
    if file_tag:
        if version != '1.3':
            lines.append('    <ChecksumType> %s </ChecksumType>' % cs_type)
        lines.append('    <%s> %s </%s>' % (file_tag, '0' * cs_len, file_tag))
    lines.append('    <BlockMap>')
    for first, last in ranges:
        span = '%d' % first if first == last else '%d-%d' % (first, last)
        attrs = ''
        if chk_attr and checksums:
            digest = hashlib.new(cs_type)
            digest.update(image[first * block_size:
                                min((last + 1) * block_size, size)])
            attrs = ' %s="%s"' % (chk_attr, digest.hexdigest())
        lines.append('        <Range%s> %s </Range>' % (attrs, span))
    lines.append('    </BlockMap>')
    lines.append('</bmap>')
    xml = '\n'.join(lines) + '\n'

    if file_tag:
        digest = hashlib.new(cs_type)
        digest.update(xml.encode())
        xml = xml.replace('0' * cs_len, digest.hexdigest(), 1)
    return image, xml


class BmapTestBase(CiTestCase):
    def setUp(self):
        super().setUp()
        self.tmp = self.tmp_dir()

    def _paths(self, image, xml, name='image'):
        image_path = os.path.join(self.tmp, name)
        bmap_path = image_path + '.bmap'
        out_path = os.path.join(self.tmp, 'out')
        with open(image_path, 'wb') as fp:
            fp.write(image)
        with open(bmap_path, 'w') as fp:
            fp.write(xml)
        return image_path, bmap_path, out_path

    def _write(self, image_path, bmap_path, out_path, fill=b'\0'):
        # a pre-existing target, as a block device node always is; fill
        # it so unmapped ranges are visibly left alone
        with open(out_path, 'wb') as fp:
            fp.write(fill * os.path.getsize(image_path))
        bmap.write_image(image_path, bmap.parse(bmap_path), out_path,
                         ['cat'])
        with open(out_path, 'rb') as fp:
            return fp.read()


class TestBmapParse(BmapTestBase):
    def _parse(self, xml):
        return bmap.parse(self._paths(b'', xml)[1])

    def test_parse_v2(self):
        _image, xml = build_bmap(4096, 10 * 4096, {0: b'A' * 4096,
                                                   8 * 4096: b'C' * 8192})
        parsed = self._parse(xml)
        self.assertEqual([(0, 0), (8, 9)],
                         [(f, l) for f, l, _c in parsed.ranges])
        self.assertEqual(3, parsed.mapped_cnt)
        self.assertEqual('sha256', parsed.cs_type)

    def test_corrupt_map_is_refused(self):
        _image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096})
        corrupt = xml.replace('chksum="', 'chksum="0', 1)
        with self.assertRaisesRegex(bmap.BmapError, 'checksum mismatch'):
            self._parse(corrupt)

    def test_truncated_map_is_refused(self):
        _image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096})
        with self.assertRaises(bmap.BmapError):
            self._parse(xml[:xml.index('</BlockMap>')])

    def test_map_without_checksum_tag_is_refused(self):
        _image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096})
        start = xml.index('    <BmapFileChecksum>')
        end = xml.index('\n', start) + 1
        with self.assertRaisesRegex(bmap.BmapError, 'no BmapFileChecksum'):
            self._parse(xml[:start] + xml[end:])

    def test_inconsistent_blocks_count_is_refused(self):
        _image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096},
                                 blocks_cnt=5)
        with self.assertRaisesRegex(bmap.BmapError, 'do not cover'):
            self._parse(xml)

    def test_unsupported_versions_are_refused(self):
        for version in ('3.0', '1.5'):
            _image, xml = build_bmap(4096, 4096, {0: b'A'}, version=version)
            with self.assertRaisesRegex(bmap.BmapError, 'not supported'):
                self._parse(xml)

    def test_variable_length_checksum_is_refused(self):
        _image, xml = build_bmap(4096, 4096, {0: b'A'}, version='1.2')
        xml = xml.replace('version="1.2"', 'version="2.0"').replace(
            '<BlockMap>', '<ChecksumType> shake_128 </ChecksumType>\n'
            '<BmapFileChecksum> 00 </BmapFileChecksum>\n<BlockMap>')
        with self.assertRaisesRegex(bmap.BmapError, 'unsupported checksum'):
            self._parse(xml)

    def test_overlapping_ranges_are_refused(self):
        # validly checksummed, but ranges 0-1 and 1-2 overlap: streaming
        # would write image block 2 to target block 1
        _image, xml = build_bmap(4096, 4 * 4096, {}, version='1.2',
                                 ranges=[(0, 1), (1, 2)])
        with self.assertRaisesRegex(bmap.BmapError, 'overlaps'):
            self._parse(xml)

    def test_descending_ranges_are_refused(self):
        _image, xml = build_bmap(4096, 4 * 4096, {},
                                 ranges=[(2, 2), (0, 0)])
        with self.assertRaisesRegex(bmap.BmapError, 'out of order'):
            self._parse(xml)

    def test_reversed_range_is_refused(self):
        _image, xml = build_bmap(4096, 4 * 4096, {}, version='1.2',
                                 ranges=[(2, 1)], mapped_cnt=0)
        with self.assertRaisesRegex(bmap.BmapError, 'is empty'):
            self._parse(xml)

    def test_range_beyond_image_is_refused(self):
        _image, xml = build_bmap(4096, 4 * 4096, {}, version='1.2',
                                 ranges=[(3, 4)])
        with self.assertRaisesRegex(bmap.BmapError, 'beyond'):
            self._parse(xml)

    def test_mapped_count_mismatch_is_refused(self):
        # a 1.2 map has no checksums: MappedBlocksCount is what catches
        # a dropped range
        _image, xml = build_bmap(4096, 4 * 4096, {0: b'A', 8192: b'B'},
                                 version='1.2', mapped_cnt=3)
        with self.assertRaisesRegex(bmap.BmapError, 'MappedBlocksCount'):
            self._parse(xml)

    def test_ranges_without_checksums_parse(self):
        _image, xml = build_bmap(4096, 4096, {0: b'A'}, checksums=False)
        parsed = self._parse(xml)
        self.assertEqual([(0, 0, None)], parsed.ranges)

    def test_find_bmap(self):
        base = os.path.join(self.tmp, 'pc.img')
        for name in ('pc.img.zst', 'pc.img.bmap', 'pc.bmap'):
            open(os.path.join(self.tmp, name), 'w').close()
        # Yocto pair: compression suffix stripped
        self.assertEqual(base + '.bmap', bmap.find_bmap(base + '.zst'))
        # an uncompressed image does not pick up an unrelated pc.bmap
        os.unlink(base + '.bmap')
        self.assertIsNone(bmap.find_bmap(base))
        open(base + '.zst.bmap', 'w').close()
        self.assertEqual(base + '.zst.bmap', bmap.find_bmap(base + '.zst'))


class TestBmapWrite(BmapTestBase):
    def test_write_mapped_ranges(self):
        written = {0: b'A' * 4096, 2 * 4096: b'B' * 4096,
                   8 * 4096: b'C' * 8192}
        image, xml = build_bmap(4096, 10 * 4096, written)
        self.assertEqual(image, self._write(*self._paths(image, xml)))

    def test_unmapped_ranges_are_left_alone(self):
        image, xml = build_bmap(4096, 3 * 4096, {4096: b'A' * 4096})
        out = self._write(*self._paths(image, xml), fill=b'S')
        self.assertEqual(b'S' * 4096 + b'A' * 4096 + b'S' * 4096, out)

    def test_write_sha512(self):
        image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096},
                                checksum_type='sha512')
        self.assertEqual(image, self._write(*self._paths(image, xml)))

    def test_write_legacy_sha1(self):
        image, xml = build_bmap(4096, 4 * 4096, {4096: b'A' * 4096},
                                version='1.3')
        self.assertEqual(image, self._write(*self._paths(image, xml)))

    def test_write_no_checksums(self):
        image, xml = build_bmap(4096, 4 * 4096, {8192: b'A' * 4096},
                                version='1.2')
        self.assertEqual(image, self._write(*self._paths(image, xml)))

    def test_write_partial_last_block(self):
        size = 4 * 4096 + 100
        image, xml = build_bmap(4096, size, {3 * 4096: b'Z' * 4196})
        self.assertEqual(image, self._write(*self._paths(image, xml)))

    def test_write_empty_map(self):
        image, xml = build_bmap(4096, 2 * 4096, {})
        self.assertEqual(image, self._write(*self._paths(image, xml)))

    def test_regular_file_target_is_sized(self):
        image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096})
        image_path, bmap_path, out_path = self._paths(image, xml)
        open(out_path, 'wb').close()
        bmap.write_image(image_path, bmap.parse(bmap_path), out_path,
                         ['cat'])
        self.assertEqual(len(image), os.path.getsize(out_path))

    def test_missing_target_is_not_created(self):
        image, xml = build_bmap(4096, 4096, {0: b'A'})
        image_path, bmap_path, out_path = self._paths(image, xml)
        with self.assertRaisesRegex(bmap.BmapWriteError, 'cannot open'):
            bmap.write_image(image_path, bmap.parse(bmap_path), out_path,
                             ['cat'])
        self.assertFalse(os.path.exists(out_path))

    def test_wrong_image_is_refused(self):
        _image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096})
        other = build_image(4 * 4096, {0: b'B' * 4096})
        with self.assertRaisesRegex(bmap.BmapWriteError, 'range 0-0'):
            self._write(*self._paths(other, xml))

    def test_short_image_is_refused(self):
        image, xml = build_bmap(4096, 4 * 4096, {2 * 4096: b'A' * 4096})
        with self.assertRaisesRegex(bmap.BmapWriteError, 'ended early'):
            self._write(*self._paths(image[:4096], xml))

    def test_short_image_on_range_boundary_is_refused(self):
        image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096})
        with self.assertRaisesRegex(bmap.BmapWriteError, 'declares'):
            self._write(*self._paths(image[:4096], xml))

    def test_long_image_is_refused(self):
        image, xml = build_bmap(4096, 4 * 4096, {0: b'A' * 4096})
        with self.assertRaisesRegex(bmap.BmapWriteError, 'declares'):
            self._write(*self._paths(image + b'x', xml))

    def test_decompressor_failure_is_reported(self):
        image, xml = build_bmap(4096, 4096, {0: b'A'})
        image_path, bmap_path, out_path = self._paths(image, xml)
        open(out_path, 'wb').close()
        with self.assertRaisesRegex(bmap.BmapWriteError, 'exit code'):
            bmap.write_image(image_path, bmap.parse(bmap_path), out_path,
                             ['sh', '-c', 'cat "$0"; exit 3'])
