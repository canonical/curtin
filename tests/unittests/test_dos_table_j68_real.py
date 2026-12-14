"""Regression fixture from actual J68 native Ubuntu Live run, Dec 3/4 2026.

Read-only mock boundary: actual config, disk dump and error;
JSON/sysfs reconstructed.
"""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

from curtin import util
from curtin.commands import block_meta_preflight as pf
from curtin.commands import block_meta_v2 as v2


class TestJ68Real(unittest.TestCase):
    def setUp(self):
        self.f = json.loads(
            (Path(__file__).parent / 'j68-real.json').read_text())
        self.cfg = self.f['config']
        self.disk = '/dev/sda'
        self.actions = [a for a in self.cfg['storage']['config']
                        if a['type'] == 'partition']
        self.calls = []
        for obj, name, args in [
            (pf, 'v2_get_path_to_disk', dict(return_value=self.disk)),
            (pf.block, 'get_blockdev_sector_size',
             dict(return_value=(512, 4096))),
            (pf.block, 'sysfs_partition_data',
             dict(return_value=self.f['kernel'])),
            (pf.block, 'kname_to_path',
             dict(side_effect=lambda n: '/dev/' + n)),
            (pf.util, 'subp', dict(side_effect=self.subp)),
        ]:
            p = patch.object(obj, name, **args)
            p.start()
            self.addCleanup(p.stop)

    def subp(self, cmd, **kwargs):
        self.calls.append(cmd[1])
        self.assertEqual('sfdisk', cmd[0])
        if cmd[1] == '--json':
            return json.dumps({'partitiontable': self.f['current']}), ''
        if cmd[1] == '--verify':
            return '', ''
        if cmd[1] == '--no-act':
            raise util.ProcessExecutionError(
                stderr=self.f['stderr'], stdout=self.f['stdout'],
                exit_code=self.f['exit_code'])
        self.fail('unexpected command ' + str(cmd))

    def result(self):
        return pf.preflight_dos_tables(self.cfg)[0]

    def test_exact_native_failure(self):
        r = self.result()
        self.assertEqual('dos_replay_rejected_preserve_possible', r['code'])
        self.assertEqual(1737, r['gap_sectors'])
        self.assertEqual(6, r['partition_number'])
        self.assertEqual(['--json', '--verify', '--no-act'], self.calls)
        self.assertEqual({'disk-sda': '/dev/sda'}, pf.run_preflight(self.cfg))

    def test_unrecognized_diagnostics_block(self):
        original = self.f['stderr']
        for extra in ['Input/output error',
                      'Partition #99 contains a ext4 signature.',
                      'Partition #3 contains a ext4 signature.',
                      'Partition #5 contains a ext4 signature.',
                      'Partition #5 contains a ext4 signature. '
                      'disk read error',
                      'Partition #1 contains a ext4 signature.',
                      'Partition #5 contains a mystery signature.']:
            with self.subTest(extra=extra):
                self.f['stderr'] = original.replace(
                    'No free sectors available.',
                    extra + '\n        No free sectors available.')
                self.assertEqual('blocked', self.result()['status'])

    def test_changed_type_never_preserved(self):
        self.actions[4]['partition_type'] = '0x82'
        self.assertEqual('blocked', self.result()['status'])

    def test_changed_kernel_never_preserved(self):
        self.f['kernel'][-1][2] += 512
        self.assertEqual('blocked', self.result()['status'])

    def test_not_preserved_never_preserved(self):
        self.actions[4]['preserve'] = False
        self.assertEqual('blocked', self.result()['status'])

    def test_verify_failure_never_preserved(self):
        orig = self.subp

        def fail(cmd, **kwargs):
            if cmd[1] == '--verify':
                raise util.ProcessExecutionError(
                    stderr='Invalid partition table', exit_code=1)
            return orig(cmd, **kwargs)

        with patch.object(pf.util, 'subp', side_effect=fail):
            self.assertEqual('sfdisk_verify_failed', self.result()['code'])

    def test_no_table_write_on_native_geometry(self):
        from curtin.storage_config import extract_storage_ordered_dict
        cfg = extract_storage_ordered_dict(self.cfg)
        info = cfg['disk-sda']
        with patch.object(v2, 'make_dname'), \
                patch.object(v2, 'disk_handler_v1'), \
                patch.object(v2, 'get_path_to_storage_volume',
                             return_value=self.disk), \
                patch.object(v2.block, 'sfdisk_info',
                             return_value=self.f['current']), \
                patch.object(v2, 'partition_verify_sfdisk_v2'), \
                patch.object(v2.DOSPartTable, 'apply') as apply, \
                patch.object(v2.block, 'wipe_volume') as wipe, \
                patch.object(v2.block, 'zero_file_at_offsets') as zero:
            context = SimpleNamespace(
                preflight_preserve_devices={'disk-sda': self.disk},
                id_to_device={})
            v2.disk_handler_v2(info, cfg, context)
            apply.assert_not_called()
            self.assertEqual(
                [call(self.disk, [1129536576000], exclusive=False)],
                zero.call_args_list)
            self.assertEqual([call('/dev/sda5', 'superblock')],
                             wipe.call_args_list)
