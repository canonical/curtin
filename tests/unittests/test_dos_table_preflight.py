# This file is part of curtin. See LICENSE file for copyright and license info.
import contextlib
import copy
import io
import json
import unittest
from argparse import Namespace
from unittest.mock import patch

from curtin import util
from curtin.commands import block_meta as bm
from curtin.commands import block_meta_preflight as pf
from curtin.commands import block_meta_v2 as v2


class TestDosPreflight(unittest.TestCase):
    def setUp(self):
        self.disk = '/dev/vda'
        self.info = dict(id='disk', type='disk', ptable='msdos', preserve=True)
        self.actions = []
        self.parts = []
        self.kernel = []
        for n, start, size, typ, flag in [
                (1, 2048, 2048, '07', 'boot'), (2, 4096, 4096, '07', None),
                (3, 8192, 32768, '0f', 'extended'),
                (4, 40960, 4096, '07', None),
                (5, 10285, 8192, '83', 'logical'),
                (6, 20214, 20746, '83', 'logical')]:
            action = dict(id='part%d' % n, type='partition', device='disk',
                          number=n, offset=start * 512, size=size * 512,
                          partition_type=typ, preserve=True)
            if flag:
                action['flag'] = flag
            self.actions.append(action)
            part = dict(node='/dev/vda%d' % n, start=start, size=size,
                        type=typ)
            if flag == 'boot':
                part['bootable'] = True
            self.parts.append(part)
            self.kernel.append(('vda%d' % n, n, start * 512,
                                1024 if n == 3 else size * 512))
        self.current = dict(label='dos', id='0x9ca9ce48', device=self.disk,
                            unit='sectors', sectorsize=512,
                            partitions=self.parts)
        self.cfg = {'storage': {'version': 2,
                                'config': [self.info] + self.actions}}
        self.fail_stage = 'replay'
        self.stderr = ('No free sectors available.\n'
                       'Failed to add #6 partition: No space left on device\n')
        self.exit_code = 1
        self.calls = []
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        for obj, name, kwargs in [
                (pf, 'v2_get_path_to_disk', dict(return_value=self.disk)),
                (pf.block, 'get_blockdev_sector_size',
                 dict(return_value=(512, 4096))),
                (pf.block, 'sysfs_partition_data',
                 dict(return_value=self.kernel)),
                (pf.block, 'kname_to_path',
                 dict(side_effect=lambda n: '/dev/' + n)),
                (pf.util, 'subp', dict(side_effect=self.subp))]:
            self.stack.enter_context(patch.object(obj, name, **kwargs))

    def subp(self, cmd, **kwargs):
        self.calls.append(cmd)
        self.assertEqual('sfdisk', cmd[0])
        stage = {'--json': 'probe', '--verify': 'verify',
                 '--no-act': 'replay'}[cmd[1]]
        if stage == 'replay':
            self.assertEqual(['sfdisk', '--no-act', '--no-reread', '--wipe',
                              'never', '--wipe-partitions', 'never',
                              '--output',
                              'Device,Start,End,Sectors', self.disk], cmd)
            self.assertEqual('C', kwargs['env']['LC_ALL'])
            self.assertIn(b'6: ', kwargs['data'])
        if stage == self.fail_stage:
            raise util.ProcessExecutionError(
                stderr=self.stderr, exit_code=self.exit_code)
        if stage == 'probe':
            return json.dumps({'partitiontable': self.current}), ''
        if stage == 'replay':
            return self.replay_output(), ''
        return '', ''

    def replay_output(self):
        lines = ['Units: sectors of 1 * 512 = 512 bytes', 'New situation:',
                 'Disklabel type: dos', 'Disk identifier: 0x9ca9ce48',
                 'Device Start End Sectors']
        for p in self.parts:
            lines.append('%s %d %d %d' % (p['node'], p['start'],
                         p['start'] + p['size'] - 1, p['size']))
        lines.append('The partition table is unchanged (--no-act).')
        return '\n'.join(lines) + '\n'

    def result(self):
        return pf.preflight_dos_tables(self.cfg)[0]

    def test_known_refusal_warning(self):
        r = self.result()
        self.assertEqual('dos_replay_rejected_preserve_possible', r['code'])
        self.assertEqual('warning', r['status'])
        self.assertEqual('preserve_existing_table', r['solution'])
        self.assertEqual(6, r['partition_number'])
        self.assertEqual(1737, r['gap_sectors'])
        self.assertEqual(4096, r['physical_sector_bytes'])
        self.assertEqual(['--json', '--verify', '--no-act'],
                         [c[1] for c in self.calls])

    def test_known_refusal_changed_type_blocked(self):
        self.actions[4]['partition_type'] = '82'
        r = self.result()
        self.assertEqual('dos_replay_allocation_rejected', r['code'])
        self.assertEqual('blocked', r['status'])

    def test_known_refusal_kernel_disagrees_blocked(self):
        self.kernel.pop()
        self.assertEqual('blocked', self.result()['status'])

    def test_verify_failure_never_replay(self):
        self.fail_stage = 'verify'
        self.assertEqual('sfdisk_verify_failed', self.result()['code'])
        self.assertEqual(['--json', '--verify'], [c[1] for c in self.calls])

    def test_probe_failure_never_replay(self):
        self.fail_stage = 'probe'
        self.assertEqual('sfdisk_probe_failed', self.result()['code'])
        self.assertEqual(1, len(self.calls))

    def test_unexpected_error_not_ignored(self):
        for stderr, rc in [('Input/output error', 1), (self.stderr, 2),
                           (self.stderr + 'I/O error', 1),
                           ('No space left on device', 1)]:
            with self.subTest(stderr=stderr, rc=rc):
                self.stderr, self.exit_code = stderr, rc
                self.assertEqual('sfdisk_replay_failed', self.result()['code'])

    def test_success(self):
        self.fail_stage = None
        self.assertEqual('ok', self.result()['status'])

    def test_scope(self):
        for key, value in [('ptable', 'gpt'), ('preserve', False),
                           ('wipe', 'superblock'),
                           ('path', 'iscsi:foo'), ('device_id', '123')]:
            with self.subTest(key=key):
                old = copy.deepcopy(self.info)
                self.info[key] = value
                self.assertEqual('not_checked', self.result()['status'])
                self.info.clear()
                self.info.update(old)
        self.assertEqual([], self.calls)

    def test_bad_geometry_plan_blocked(self):
        self.actions.pop(2)  # no extended partition
        self.cfg['storage']['config'] = [self.info] + self.actions
        self.assertEqual('partition_plan_failed', self.result()['code'])

    def command(self, preview=False):
        return Namespace(testmode=True, config=self.cfg, devices=['/dev/vda5'],
                         force_mode=False, mode='custom',
                         partition_preflight_only=preview)

    def test_block_before_clear_holders(self):
        self.actions[4]['partition_type'] = '82'
        with patch.object(bm, 'meta_clear') as clear, \
                patch.object(bm, 'meta_custom') as custom:
            with self.assertRaises(pf.PartitionPreflightError):
                bm.block_meta(self.command())
            clear.assert_not_called()
            custom.assert_not_called()

    def test_warning_continues_normal_path(self):
        with patch.object(bm, 'meta_clear') as clear, \
                patch.object(bm, 'meta_custom') as custom:
            bm.block_meta(self.command())
            clear.assert_called_once()
            custom.assert_called_once()

    def test_preview_no_writes_or_clear_holders(self):
        for stage, expected in [('replay', 0), ('verify', 1), (None, 0)]:
            with self.subTest(stage=stage):
                self.fail_stage = stage
                with patch.object(bm, 'meta_clear') as clear, \
                        patch.object(bm, 'meta_custom') as custom, \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(
                        expected, bm.block_meta(self.command(True)))
                    self.assertEqual(
                        1, json.loads(out.getvalue())['schema_version'])
                    clear.assert_not_called()
                    custom.assert_not_called()

    def test_preview_unsupported_scope(self):
        self.info['ptable'] = 'gpt'
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(2, bm.block_meta(self.command(True)))
        self.assertEqual(
            'not_checked',
            json.loads(out.getvalue())['diagnostics'][0]['status'])
        self.assertEqual([], self.calls)

    def test_handler_refuses_if_approved_layout_changed(self):
        from types import SimpleNamespace
        config = {a['id']: a for a in [self.info] + self.actions}
        context = SimpleNamespace(
            preflight_preserve_devices={'disk': self.disk})
        self.actions[4]['partition_type'] = '82'
        self.stack.enter_context(patch.object(v2, 'disk_handler_v1'))
        self.stack.enter_context(patch.object(v2, 'get_path_to_storage_volume',
                                              return_value=self.disk))
        self.stack.enter_context(patch.object(v2.block, 'sfdisk_info',
                                              return_value=self.current))
        self.stack.enter_context(
            patch.object(v2, 'partition_verify_sfdisk_v2'))
        with patch.object(v2.DOSPartTable, 'apply') as apply, \
                patch.object(v2.block, 'wipe_volume') as wipe, \
                patch.object(v2.block, 'zero_file_at_offsets') as zero:
            with self.assertRaisesRegex(RuntimeError, 'no longer matches'):
                v2.disk_handler_v2(self.info, config, context)
            apply.assert_not_called()
            wipe.assert_not_called()
            zero.assert_not_called()

    def test_existing_physical_alignment_warnings(self):
        self.stderr = ('Partition 5 does not start on physical sector '
                       'boundary.\nPartition 6 does not start on physical '
                       'sector boundary.\n'
                       + self.stderr)
        self.assertEqual('warning', self.result()['status'])
        self.stderr = ('Partition 1 does not start on physical sector '
                       'boundary.\n' + self.stderr)
        self.assertEqual('blocked', self.result()['status'])

    def test_replay_success_wrong_start(self):
        self.fail_stage = None
        original = self.replay_output()
        p = self.parts[-1]
        wrong = original.replace('%s %d %d %d' % (
            p['node'], p['start'], p['start'] + p['size'] - 1, p['size']),
            '%s %d %d %d' % (p['node'], p['start'] + 6,
                             p['start'] + p['size'] + 5, p['size']))
        with patch.object(self, 'replay_output', return_value=wrong):
            r = self.result()
            self.assertEqual('dos_replay_geometry_mismatch', r['code'])
            self.assertEqual('blocked', r['status'])
            self.assertEqual([dict(partition_number=6,
                                   requested=dict(start=20214, size=20746),
                                   simulated=dict(start=20220, size=20746))],
                             r['differences'])
            with patch.object(bm, 'meta_clear') as clear, \
                    patch.object(bm, 'meta_custom') as custom:
                with self.assertRaises(pf.PartitionPreflightError):
                    bm.block_meta(self.command())
                clear.assert_not_called()
                custom.assert_not_called()
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(1, bm.block_meta(self.command(True)))
                self.assertEqual(
                    r, json.loads(out.getvalue())['diagnostics'][0])
                clear.assert_not_called()
                custom.assert_not_called()

    def test_replay_success_wrong_size(self):
        self.fail_stage = None
        wrong = self.replay_output().replace('20214 40959 20746',
                                             '20214 40958 20745')
        with patch.object(self, 'replay_output', return_value=wrong):
            r = self.result()
        self.assertEqual('dos_replay_geometry_mismatch', r['code'])
        self.assertEqual(20745, r['differences'][0]['simulated']['size'])

    def test_replay_missing_partition(self):
        self.fail_stage = None
        wrong = self.replay_output().replace(
            '/dev/vda6 20214 40959 20746\n', '')
        with patch.object(self, 'replay_output', return_value=wrong):
            r = self.result()
        self.assertEqual('dos_replay_geometry_mismatch', r['code'])
        self.assertIsNone(r['differences'][0]['simulated'])

    def test_replay_extra_partition(self):
        self.fail_stage = None
        wrong = self.replay_output().replace(
            'The partition table is unchanged',
            '/dev/vda7 45056 45056 1\nThe partition table is unchanged')
        with patch.object(self, 'replay_output', return_value=wrong):
            r = self.result()
        self.assertEqual('dos_replay_geometry_mismatch', r['code'])
        self.assertIsNone(r['differences'][0]['requested'])

    def test_replay_malformed_output_blocks(self):
        self.fail_stage = None
        output = self.replay_output()
        cases = ['', output.replace('New situation:', 'Old situation:'),
                 output + 'New situation:\n',
                 output.replace('Device Start End Sectors',
                                'Device Start Size'),
                 output.replace('Disklabel type: dos', 'Disklabel type: gpt'),
                 output.replace('0x9ca9ce48', '0x12345678'),
                 output.replace('512 bytes', '4096 bytes'),
                 output.replace('/dev/vda6', '/dev/vdb6'),
                 output.replace('/dev/vda6', '/dev/vda5'),
                 output.replace('20214 40959 20746', '20214 40959 20745'),
                 output.replace('20214 40959 20746', '0 0 1'),
                 output.replace('20214 40959 20746',
                                '4294967296 4294967296 1'),
                 output.replace('The partition table is unchanged '
                                '(--no-act).', ''),
                 output + 'Unexpected trailing output\n']
        for wrong in cases:
            with self.subTest(wrong=wrong), \
                    patch.object(self, 'replay_output', return_value=wrong):
                r = self.result()
                self.assertEqual('partition_replay_geometry_failed', r['code'])
                self.assertEqual('blocked', r['status'])

    def test_replay_ignores_old_table_and_partition_row_order(self):
        self.fail_stage = None
        output = self.replay_output().splitlines()
        old = ['Old situation:', 'Device Start End Sectors', '/dev/vda6 1 1 1']
        shuffled = (output[:1] + old + output[1:5] + output[5:-1][::-1]
                    + output[-1:])
        with patch.object(self, 'replay_output',
                          return_value='\n'.join(shuffled)):
            self.assertEqual('ok', self.result()['status'])

    def test_replay_nvme_names(self):
        output = self.replay_output().replace('/dev/vda', '/dev/nvme0n1p')
        actual = pf._replay_geometry(output, '/dev/nvme0n1', 512, '0x9ca9ce48')
        self.assertEqual(dict(start=20214, size=20746), actual[6])

    def test_replay_mmc_names(self):
        output = self.replay_output().replace('/dev/vda', '/dev/mmcblk0p')
        actual = pf._replay_geometry(output, '/dev/mmcblk0', 512, '0x9ca9ce48')
        self.assertEqual(dict(start=20214, size=20746), actual[6])

    def test_plan_rejects_non_sector_offset(self):
        self.actions[-1]['offset'] += 1
        self.assertEqual('partition_plan_failed', self.result()['code'])
        self.assertNotIn('--no-act', [c[1] for c in self.calls])

    def test_plan_rejects_non_sector_size(self):
        self.actions[-1]['size'] += 1
        self.assertEqual('partition_plan_failed', self.result()['code'])
        self.assertNotIn('--no-act', [c[1] for c in self.calls])

    def test_plan_rejects_renumbering(self):
        self.actions[-1]['number'] = 7
        self.assertEqual('partition_plan_failed', self.result()['code'])
        self.assertNotIn('--no-act', [c[1] for c in self.calls])

    def test_plan_rejects_duplicate_number(self):
        self.actions[-1]['number'] = 5
        self.assertEqual('partition_plan_failed', self.result()['code'])
        self.assertNotIn('--no-act', [c[1] for c in self.calls])

    def test_replay_known_order_notice(self):
        self.fail_stage = None
        output = self.replay_output().replace(
            'The partition table is unchanged',
            'Partition table entries are not in disk order.\n'
            'The partition table is unchanged')
        with patch.object(self, 'replay_output', return_value=output):
            self.assertEqual('ok', self.result()['status'])
