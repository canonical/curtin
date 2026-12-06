# This file is part of curtin. See LICENSE file for copyright and license info.
"""Read-only preflight for explicit preserved DOS disk layouts.

This checks the partition-table operation, not the complete installation.
Unknown failures never authorize the preservation fallback.
"""
import json
import os
import re

from curtin import block, util
from curtin.commands.block_meta import v2_get_path_to_disk
from curtin.commands.block_meta_v2 import (DOSPartTable, _find_part_info,
                                           _unchanged_dos_table)
from curtin.log import LOG
from curtin.storage_config import extract_storage_ordered_dict


class PartitionPreflightError(RuntimeError):
    def __init__(self, diagnostics):
        self.diagnostics = diagnostics
        super().__init__('Partition preflight blocked: ' +
                         json.dumps(diagnostics, sort_keys=True))


def _result(info, disk, code, status, message, **details):
    return dict(disk_id=info['id'], device=disk, code=code, status=status,
                message=message, **details)


def _tool_error(error):
    return dict(tool='sfdisk', exit_code=error.exit_code,
                stderr=error.stderr, stdout=error.stdout,
                reason=error.reason)


def _run_sfdisk(args, **kwargs):
    env = dict(os.environ, LC_ALL='C')
    return util.subp(['sfdisk'] + args, capture=True, env=env, **kwargs)


def _replay_geometry(stdout, disk, logical, label_id):
    """Read only the final DOS table from C-locale sfdisk --no-act output.

    This is a human-readable interface, not a JSON protocol. Unrecognized or
    incomplete output must never be treated as evidence of an exact replay.
    """
    lines = stdout.splitlines()
    if lines.count('New situation:') != 1:
        raise ValueError('Missing or ambiguous simulated partition table')
    index = lines.index('New situation:')
    units = 'Units: sectors of 1 * {0} = {0} bytes'.format(logical)
    if lines[:index].count(units) != 1:
        raise ValueError('Unexpected simulated sector unit')
    final = [line.strip() for line in lines[index + 1:] if line.strip()]
    if (len(final) < 5 or final[0] != 'Disklabel type: dos'
            or not re.fullmatch(r'Disk identifier: 0x[0-9a-fA-F]{8}', final[1])
            or (label_id is not None and
                final[1].lower() != 'disk identifier: ' + label_id.lower())
            or final[2].split() != ['Device', 'Start', 'End', 'Sectors']
            or final[-1] != 'The partition table is unchanged (--no-act).'):
        raise ValueError('Unrecognized simulated DOS table format')
    # sfdisk prints this exact informational line for MBR entries whose
    # numbering and physical order differ (including an extended container).
    if final[-2] == 'Partition table entries are not in disk order.':
        del final[-2]
    if len(final) < 5:
        raise ValueError('Missing simulated partition rows')
    prefix = disk + ('p' if disk[-1].isdigit() else '')
    pattern = re.compile(re.escape(prefix) +
                         r'([1-9][0-9]*)\s+([0-9]+)\s+([0-9]+)\s+([0-9]+)')
    result = {}
    for line in final[3:-1]:
        match = pattern.fullmatch(line)
        if match is None:
            raise ValueError('Unrecognized simulated partition row')
        number, start, end, size = map(int, match.groups())
        if (number in result or start < 1 or size < 1
                or end != start + size - 1 or end >= 2**32):
            raise ValueError('Invalid or duplicate simulated partition row')
        result[number] = dict(start=start, size=size)
    return result


def _requested_geometry(actions, table):
    """Check that rendering did not truncate bytes or renumber the plan."""
    result = {}
    for action, entry in zip(actions, table.entries):
        if (type(action['number']) is not int or action['number'] < 1
                or entry.number != action['number'] or entry.number in result
                or util.human2bytes(action['offset']) !=
                table.sectors2bytes(entry.start)
                or util.human2bytes(action['size']) !=
                table.sectors2bytes(entry.size)
                or entry.start < 1 or entry.size < 1
                or entry.start + entry.size > 2**32):
            raise ValueError('Explicit partition geometry cannot be rendered '
                             'exactly: ' + str(action['id']))
        result[entry.number] = dict(start=entry.start, size=entry.size)
    return result


def check_preserved_dos_table(disk, info, actions):
    """Check one eligible disk; no filesystem or partition writes."""
    stage = 'probe'
    try:
        logical, physical = block.get_blockdev_sector_size(disk)
        out, _ = _run_sfdisk(['--json', disk])
        current = json.loads(out)['partitiontable']
        if (current['label'] != 'dos' or current['unit'] != 'sectors'
                or current.get('sectorsize') != logical
                or os.path.realpath(current['device']) !=
                os.path.realpath(disk)):
            raise ValueError(
                'Existing table type, device or sector size differs')
        partitions = block.sysfs_partition_data(disk)
        stage = 'plan'
        table = DOSPartTable(logical)
        for action in actions:
            entry = table.add(action)
            if action.get('preserve'):
                entry.preserve(_find_part_info(current, entry.start))
        table.preserve(current)
        expected = _requested_geometry(actions, table)
        stage = 'verify'
        unchanged = _unchanged_dos_table(disk, info, actions, table,
                                         current, partitions)
        if not unchanged:
            _run_sfdisk(['--verify', disk])
        stage = 'replay'
        stdout, _ = _run_sfdisk(
            ['--no-act', '--no-reread', '--wipe', 'never',
             '--wipe-partitions', 'never', '--output',
             'Device,Start,End,Sectors', disk],
            data=table.render().encode('ascii'))
        stage = 'replay_geometry'
        actual = _replay_geometry(stdout, disk, logical, table.label_id)
        if actual != expected:
            differences = [dict(partition_number=n, requested=expected.get(n),
                                simulated=actual.get(n))
                           for n in sorted(set(expected) | set(actual))
                           if expected.get(n) != actual.get(n)]
            return _result(
                info, disk, 'dos_replay_geometry_mismatch', 'blocked',
                'sfdisk accepted the simulation but returned a different '
                'partition geometry; no writes authorized.',
                solution='review_partition_plan', differences=differences,
                logical_sector_bytes=logical)
    except util.ProcessExecutionError as error:
        details = _tool_error(error)
        if stage == 'replay':
            # Match only the observed allocation refusal, not arbitrary
            # I/O errors or all nonzero return codes. LC_ALL=C above.
            match = re.search(r'^\s*Failed to add #(\d+) partition: '
                              r'No space left on device\s*$',
                              error.stderr, re.MULTILINE)
            # On 512e, sfdisk can also warn about the existing physical
            # alignment. Only disregard precisely identified alignment
            # warnings for partitions actually off a physical boundary.
            lines = [line.strip() for line in error.stderr.splitlines()
                     if line.strip()]
            unaligned = {
                'Partition %d does not start on physical sector boundary.'
                % e.number for e in table.entries
                if physical > logical and (e.start * logical) % physical}
            lines = [line for line in lines if line not in unaligned]
            # J68: real sfdisk also reports existing filesystem signatures
            # during a dry run. Recognize only the observed NTFS/ext4
            # notices for corresponding, already verified preserved entries.
            # Do not relax the gate for changed layouts or unknown errors.
            if unchanged:
                signature_notices = set()
                for e in table.entries:
                    typ = int(e.type, 16)
                    signature = {0x07: 'ntfs', 0x83: 'ext4'}.get(typ)
                    if signature is not None:
                        signature_notices.add(
                            'Partition #%d contains a %s signature.' %
                            (e.number, signature))
                remaining = []
                for line in lines:
                    if line in signature_notices:
                        signature_notices.remove(line)
                    else:
                        remaining.append(line)
                lines = remaining
            if (error.exit_code == 1 and match
                    and lines == ['No free sectors available.',
                                  match.group(0).strip()]):
                number = int(match.group(1))
                entry = next((e for e in table.entries
                              if e.number == number), None)
                if entry is not None and number > 4:
                    details.update(partition_number=number,
                                   logical_sector_bytes=logical,
                                   physical_sector_bytes=physical)
                    previous = next((e for e in table.entries
                                     if e.number == number - 1), None)
                    if previous is not None and previous.number > 4:
                        details['gap_sectors'] = (entry.start - previous.start
                                                  - previous.size)
                    if unchanged:
                        return _result(
                            info, disk,
                            'dos_replay_rejected_preserve_possible',
                            'warning', 'sfdisk rejected reconstruction of a '
                            'verified unchanged DOS table; retain the '
                            'existing table without forcing sfdisk.',
                            solution='preserve_existing_table', **details)
                    return _result(
                        info, disk, 'dos_replay_allocation_rejected',
                        'blocked',
                        'sfdisk rejected the requested DOS layout. The plan '
                        'is not proven identical to the existing table.',
                        solution='review_partition_plan', **details)
        return _result(info, disk, 'sfdisk_' + stage + '_failed', 'blocked',
                       'sfdisk failed during ' + stage +
                       '; no safe continuation established.',
                       solution='inspect_diagnostic', **details)
    except Exception as error:
        # Fail closed on a malformed plan or unexpected probe error.
        LOG.debug('Partition preflight exception', exc_info=True)
        return _result(info, disk, 'partition_' + stage + '_failed', 'blocked',
                       str(error), solution='inspect_diagnostic')
    return _result(info, disk, 'dos_replay_accepted', 'ok',
                   'sfdisk accepted the simulation with matching '
                   'partition geometry.',
                   unchanged=unchanged)


def preflight_dos_tables(cfg):
    """Return diagnostics with explicit scope for callers and frontends."""
    storage = cfg.get('storage') or {}
    if storage.get('version') != 2 or not storage.get('config'):
        return [dict(code='storage_version_not_checked', status='not_checked',
                     message='Only storage configuration version 2 is '
                             'checked.')]
    actions = extract_storage_ordered_dict(cfg)
    results = []
    for info in actions.values():
        if info.get('type') != 'disk':
            continue
        parts = [a for a in actions.values() if a.get('type') == 'partition'
                 and a.get('device') == info['id']]
        if (info.get('ptable') != 'msdos' or info.get('preserve') is not True
                or info.get('wipe') or info.get('device_id')
                or (info.get('path') or '').startswith('iscsi:') or not parts
                or any(a.get('resize') or 'offset' not in a
                       or 'number' not in a or 'size' not in a
                       for a in parts)):
            results.append(_result(
                info, None, 'disk_not_checked', 'not_checked',
                'Outside explicit preserved DOS scope.'))
            continue
        try:
            disk = v2_get_path_to_disk(info)
        except (OSError, ValueError, KeyError, TypeError) as error:
            results.append(_result(info, None, 'disk_resolution_failed',
                                   'blocked', str(error)))
            continue
        # First implementation: locally attached conventional whole disks.
        if not re.fullmatch(
                r'/dev/(?:[svh]d[a-z]+|nvme\d+n\d+|mmcblk\d+)', disk):
            results.append(_result(
                info, disk, 'disk_not_checked', 'not_checked',
                'Device class outside preflight scope.'))
            continue
        results.append(check_preserved_dos_table(disk, info, parts))
    if not results:
        results.append(dict(code='no_disk_checked', status='not_checked',
                            message='No disk action was checked.'))
    # Compound storage actions are not validated by this checker. They are
    # deliberately reported separately rather than claimed as covered.
    if any(a.get('type') not in ('disk', 'partition', 'format', 'mount')
           for a in actions.values()):
        results.append(dict(code='compound_storage_not_checked',
                            status='not_checked',
                            message='Compound storage actions not checked.'))
    return results


def run_preflight(cfg, preview=False):
    diagnostics = preflight_dos_tables(cfg)
    for item in diagnostics:
        logger = (LOG.warning if item['status'] in ('warning', 'blocked')
                  else LOG.info)
        logger('Partition preflight: %s', json.dumps(item, sort_keys=True))
    if preview:
        print(json.dumps(dict(schema_version=1, scope='dos_partition_table',
                              diagnostics=diagnostics), sort_keys=True))
        if any(d['status'] == 'blocked' for d in diagnostics):
            return 1
        return (2 if any(d['status'] == 'not_checked' for d in diagnostics)
                else 0)
    if any(d['status'] == 'blocked' for d in diagnostics):
        raise PartitionPreflightError(diagnostics)
    return {d['disk_id']: d['device'] for d in diagnostics
            if d['code'] == 'dos_replay_rejected_preserve_possible'}
