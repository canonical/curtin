# This file is part of curtin. See LICENSE file for copyright and license info.
import copy
import unittest
from unittest.mock import call, patch

from curtin.commands import block_meta_v2 as v2


class TestUnchangedDosTable(unittest.TestCase):
    def setUp(self):
        self.disk = '/dev/vda'
        self.info = {'id': 'disk', 'type': 'disk', 'ptable': 'msdos',
                     'preserve': True}
        self.actions = []
        self.parts = []
        self.kernel = []
        geometry = [(1, 2048, 2048, '07', 'boot'),
                    (2, 4096, 4096, '07', None),
                    (3, 8192, 32768, '0f', 'extended'),
                    (4, 40960, 4096, '07', None),
                    (5, 10285, 8192, '83', 'logical'),
                    (6, 20214, 20746, '83', 'logical')]
        for n, start, size, typ, flag in geometry:
            action = dict(id='part%d' % n, type='partition', device='disk',
                          number=n, offset=start * 512, size=size * 512,
                          partition_type='0x' + typ, preserve=True)
            if flag:
                action['flag'] = flag
            self.actions.append(action)
            part = dict(node='/dev/vda%d' % n, start=start, size=size,
                        type=typ.lstrip('0'))
            if flag == 'boot':
                part['bootable'] = True
            self.parts.append(part)
            self.kernel.append(('vda%d' % n, n, start * 512,
                                1024 if n == 3 else size * 512))
        self.current = dict(label='dos', id='0x9ca9ce48', device=self.disk,
                            unit='sectors', sectorsize=512,
                            partitions=self.parts)
        self.path = patch.object(v2.block, 'kname_to_path',
                                 side_effect=lambda n: '/dev/' + n).start()
        self.subp = patch.object(v2.util, 'subp').start()
        self.addCleanup(patch.stopall)

    def table(self):
        table = v2.DOSPartTable(512)
        for action in self.actions:
            table.add(action)
        table.preserve(self.current)
        return table

    def check(self, table=None):
        return v2._unchanged_dos_table(
            self.disk, self.info, self.actions, table or self.table(),
            self.current, self.kernel)

    def test_exact(self):
        self.assertTrue(self.check())
        self.subp.assert_called_once_with(['sfdisk', '--verify', self.disk],
                                          capture=True)

    def test_wipe_filesystem_is_independent(self):
        self.actions[4]['wipe'] = 'superblock'
        self.assertTrue(self.check())

    def test_order_of_kernel_and_json(self):
        self.parts.reverse()
        self.kernel.reverse()
        self.assertTrue(self.check())

    def test_changes_and_incomplete_data(self):
        cases = [
            ('new', lambda: self.actions[4].update(preserve=False)),
            ('resize', lambda: self.actions[4].update(resize=True)),
            ('size', lambda: self.actions[4].update(size=8191 * 512)),
            ('offset', lambda: self.actions[4].update(offset=10286 * 512)),
            ('type', lambda: self.actions[4].update(partition_type='0x82')),
            ('boot', lambda: self.actions[0].pop('flag')),
            ('number', lambda: self.actions[5].update(number=7)),
            ('delete', lambda: self.actions.pop()),
            ('whole-disk wipe', lambda: self.info.update(wipe='superblock')),
            ('disk not preserved', lambda: self.info.update(preserve=False)),
            ('wrong sector size',
             lambda: self.current.update(sectorsize=4096)),
            ('unknown table field', lambda: self.current.update(extra=1)),
            ('unknown partition field', lambda: self.parts[1].update(extra=1)),
            ('wrong unit', lambda: self.current.update(unit='bytes')),
            ('wrong disk', lambda: self.current.update(device='/dev/vdb')),
            ('bad id', lambda: self.current.update(id='0x123')),
            ('missing kernel partition', lambda: self.kernel.pop()),
            ('kernel size mismatch', lambda: self.kernel.__setitem__(
                4, ('vda5', 5, 10285 * 512, 8191 * 512))),
            ('missing type', lambda: self.actions[4].pop('partition_type')),
        ]
        for name, change in cases:
            with self.subTest(name=name):
                orig = copy.deepcopy((self.info, self.actions, self.current,
                                      self.kernel))
                change()
                self.assertFalse(self.check())
                self.info, self.actions, self.current, self.kernel = orig
                self.parts = self.current['partitions']
        self.subp.assert_not_called()

    def test_changed_disk_id(self):
        table = self.table()
        table.label_id = '0x12345678'
        self.assertFalse(self.check(table))

    def test_gpt_unaffected(self):
        self.assertFalse(self.check(v2.GPTPartTable(512)))

    def test_verify_failure_propagates(self):
        self.subp.side_effect = v2.util.ProcessExecutionError(exit_code=1)
        with self.assertRaises(v2.util.ProcessExecutionError):
            self.check()

    def handler(self):
        config = {a['id']: a for a in [self.info] + self.actions}
        with patch.object(v2, 'disk_handler_v1'), \
             patch.object(v2, 'get_path_to_storage_volume',
                          return_value=self.disk), \
             patch.object(v2.block, 'get_blockdev_sector_size',
                          return_value=(512, 4096)), \
             patch.object(v2.block, 'sfdisk_info',
                          return_value=self.current), \
             patch.object(v2.block, 'sysfs_partition_data',
                          return_value=self.kernel), \
             patch.object(v2, 'partition_verify_sfdisk_v2'), \
             patch.object(v2.block, 'wipe_volume') as wipe, \
             patch.object(v2.block, 'zero_file_at_offsets') as zero, \
             patch.object(v2.DOSPartTable, 'apply') as apply:
            v2.disk_handler_v2(self.info, config, None)
            return (apply.call_args_list, wipe.call_args_list,
                    zero.call_args_list)

    def test_handler_preserves_table_but_wipes_selected_partition(self):
        self.actions[4]['wipe'] = 'superblock'
        apply, wipe, zero = self.handler()
        self.assertEqual([], apply)
        self.assertEqual([call('/dev/vda5', 'superblock')], wipe)
        self.assertEqual(
            [call(self.disk, [10285 * 512], exclusive=False)], zero)

    def test_handler_type_change_still_applies(self):
        self.actions[4]['partition_type'] = '0x82'
        apply, wipe, zero = self.handler()
        self.assertEqual([call(self.disk)], apply)
        self.assertEqual([], wipe)
        self.assertEqual([], zero)
