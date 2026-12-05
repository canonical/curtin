# This file is part of curtin. See LICENSE file for copyright and license info.
import copy
import json
from unittest import mock

from parameterized import parameterized

from curtin import storage_config, util
from curtin.storage_config import LOG as SCLogger
from curtin.storage_config import (BcacheParser, BlockdevParser, DasdParser,
                                   DmcryptParser, FilesystemParser, LvmParser,
                                   MountParser)
from curtin.storage_config import ProbertParser as baseparser
from curtin.storage_config import (RaidParser, ZfsParser,
                                   decode_libblkid_string,
                                   ptable_part_type_to_flag, select_configs)

from .helpers import CiTestCase, skipUnlessJsonSchema


class TestStorageConfigSchema(CiTestCase):

    @skipUnlessJsonSchema()
    def test_storage_config_schema_is_valid_draft7(self):
        import jsonschema
        schema = storage_config.STORAGE_CONFIG_SCHEMA
        jsonschema.Draft4Validator.check_schema(schema)

    @skipUnlessJsonSchema()
    def test_disk_schema_accepts_nvme_eui(self):
        disk = {
            "id": "disk-nvme0n1",
            "path": "/dev/nvme0n1",
            "serial": "Samsung SSD 960 EVO 250GB_S3ESNX0JB35041V",
            "type": "disk",
            "wwn": "eui.0025385b71b1313e"
        }
        config = {'config': [disk], 'version': 1}
        storage_config.validate_config(config)

    @skipUnlessJsonSchema()
    def test_disk_schema_accepts_nvme_uuid(self):
        disk = {
            "id": "disk-nvme0n1",
            "path": "/dev/nvme0n1",
            "serial": "Samsung SSD 960 EVO 250GB_S3ESNX0JB35041V",
            "type": "disk",
            "wwn": "uuid.344343304d3000150025384500000004"
        }
        config = {'config': [disk], 'version': 1}
        storage_config.validate_config(config)

    @skipUnlessJsonSchema()
    def test_disk_schema_accepts_nvme_wwid(self):
        disk = {
            "id": "disk-nvme0n1",
            "path": "/dev/nvme0n1",
            "serial": "CT500P1SSD8_1925E20E7B65",
            "type": "disk",
            "wwn": ("nvme.c0a9-313932354532304537423030-"
                    "4354353030503153534438-00000001"),
        }
        config = {'config': [disk], 'version': 1}
        storage_config.validate_config(config)

    @skipUnlessJsonSchema()
    def test_disk_schema_accepts_missing_ptable(self):
        disk = {
            "id": "disk-vdc",
            "path": "/dev/vdc",
            "type": "disk",
        }
        config = {'config': [disk], 'version': 1}
        storage_config.validate_config(config)

    @skipUnlessJsonSchema()
    def test_format_schema_arbitrary_fstype_if_preserve(self):
        format = {
            "fstype": "BitLocker",
            "id": "format-partition-sda3",
            "preserve": True,
            "type": "format",
            "volume": "partition-sda3"
        }
        config = {'config': [format], 'version': 1}
        storage_config.validate_config(config)

    @skipUnlessJsonSchema()
    def test_format_schema_arbitrary_fstype_fail_when_preserve_false(self):
        format = {
            "fstype": "BitLocker",
            "id": "format-partition-sda3",
            "preserve": False,
            "type": "format",
            "volume": "partition-sda3"
        }
        config = {'config': [format], 'version': 1}
        with self.assertRaises(ValueError):
            storage_config.validate_config(config)

    @skipUnlessJsonSchema()
    def test_format_schema_arbitrary_fstype_fail_when_no_preserve(self):
        format = {
            "fstype": "BitLocker",
            "id": "format-partition-sda3",
            "type": "format",
            "volume": "partition-sda3"
        }
        config = {'config': [format], 'version': 1}
        with self.assertRaises(ValueError):
            storage_config.validate_config(config)


class TestDecodeLibblkidString(CiTestCase):
    def test_easy(self):
        self.assertEqual("Hello", decode_libblkid_string("Hello"))

    def test_ascii_with_symbols(self):
        self.assertEqual("Hello, World!",
                         decode_libblkid_string(r"Hello\x2c\x20World\x21"))

    @parameterized.expand((
        ('¡Mi partición!', '¡Mi\\x20partición\\x21'),
        ('Мой раздел!', 'Мой\\x20раздел\\x21'),
        ('我的分区！', '我的分区！'),
        ('私のパーティション！', '私のパーティション！'),
        ('내 파티션!', '내\\x20파티션\\x21'),
        ('قسمتي!', 'قسمتي\\x21'),
        ('Mój partycja!', 'Mój\\x20partycja\\x21'),
        ('मेरी पार्टीशन!', 'मेरी\\x20पार्टीशन\\x21'),
        ('جزءي!', 'جزءي\\x21'),
        ('Таман!', 'Таман\\x21'),
        ('我的磁盘分区！', '我的磁盘分区！'),
        ('मेरी विभाजन!', 'मेरी\\x20विभाजन\\x21'),
        ('我的磁碟分區!', '我的磁碟分區\\x21'),
    ))
    def test_multibyte_utf8(self, name: str, encoded_name: str):
        # Multibyte characters are typically not escaped
        self.assertEqual(name, decode_libblkid_string(encoded_name))


class TestProbertParser(CiTestCase):

    invalid_inputs = [None, '', {}, [], set()]

    # XXX: Parameterize me
    def test_probert_parser_raises_valueerror(self):
        """ ProbertParser raises ValueError on none-ish input. """
        for invalid in self.invalid_inputs:
            with self.assertRaises(ValueError):
                storage_config.ProbertParser(invalid)

    def test_probert_parser_stores_probe_data(self):
        """ ProbertParser stores probe_data in instance. """
        probe_data = {'blockdev': {self.random_string(): {}}}
        self.assertDictEqual(probe_data, baseparser(probe_data).probe_data)

    def test_probert_parser_sets_probe_data_key_attr(self):
        """ ProbertParser sets probe_data_key attribute if in probe_data. """
        probe_data = {'blockdev': {self.random_string(): self.random_string()}}

        class bdparser(baseparser):
            probe_data_key = 'blockdev'

        bdp = bdparser(probe_data)
        self.assertTrue(hasattr(bdp, 'blockdev_data'))
        self.assertDictEqual(probe_data['blockdev'],
                             getattr(bdp, 'blockdev_data'))

    def test_probert_parser_handles_missing_required_probe_data_key(self):
        """ ProbertParser handles missing probe_data_key_data. """
        key = self.random_string()
        probe_data = {'blockdev': {self.random_string(): self.random_string()}}

        class bdparser(baseparser):
            probe_data_key = key

        self.assertIsNotNone(bdparser(probe_data))

    def test_looks_like_ldm_disk__one_part_and_matching(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "partitiontable": {
                "label": "dos",
                "partitions": [
                    {"node": "/dev/sda1", "type": "42"},
                ]
            }
        }
        self.assertTrue(baseparser.looks_like_ldm_disk(blockdev))

    def test_looks_like_ldm_disk__3_parts_all_matching(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "partitiontable": {
                "label": "dos",
                "partitions": [
                    {"node": "/dev/sda1", "type": "42"},
                    {"node": "/dev/sda2", "type": "42"},
                    {"node": "/dev/sda3", "type": "42"},
                ]
            }
        }
        self.assertTrue(baseparser.looks_like_ldm_disk(blockdev))

    def test_looks_like_ldm_disk__some_matching_part(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "partitiontable": {
                "label": "dos",
                "partitions": [
                    {"node": "/dev/sda1", "type": "0"},
                    {"node": "/dev/sda2", "type": "42"},
                ]
            }
        }
        # According to the kernel, a single partition having type 42 could
        # still reveal the presence of a dynamic disk. However, the kernel does
        # more tests that we are not doing. In bug reports, I've only seen
        # scenarios where all partitions have type 42 or none have.
        # For now, we don't consider the disk to be dynamic if not all
        # partitions have type 42. But this could change in the future.
        self.assertFalse(baseparser.looks_like_ldm_disk(blockdev))

    def test_looks_like_ldm_disk__no_parts(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "partitiontable": {
                "label": "dos",
                "partitions": [
                ]
            }
        }
        self.assertFalse(baseparser.looks_like_ldm_disk(blockdev))

    def test_looks_like_ldm_disk__no_ptable(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
        }
        self.assertFalse(baseparser.looks_like_ldm_disk(blockdev))

    def test_has_partition_at_offset_zero(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "partitiontable": {
                "label": "dos",
                "partitions": [
                    {"node": "/dev/sda1", "start": 0, "size": 10303640},
                    {"node": "/dev/sda2", "start": 10303640, "size": 10144},
                ]
            }
        }
        self.assertTrue(baseparser.has_partition_at_offset_zero(blockdev))

    def test_has_partition_at_offset_zero__no_such_part(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "partitiontable": {
                "label": "dos",
                "partitions": [
                    {"node": "/dev/sda1", "start": 2048, "size": 10303640},
                ]
            }
        }
        self.assertFalse(baseparser.has_partition_at_offset_zero(blockdev))

    def test_has_partition_at_offset_zero__no_ptable(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
        }
        self.assertFalse(baseparser.has_partition_at_offset_zero(blockdev))

    def test_detect_partition_scheme__unpartitioned(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
        }
        self.assertIsNone(baseparser.detect_partition_scheme(blockdev))

    def test_detect_partition_scheme__gpt(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "ID_PART_TABLE_TYPE": "gpt",
        }
        self.assertEqual("gpt", baseparser.detect_partition_scheme(blockdev))

    def test_detect_partition_scheme__dos(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "ID_PART_TABLE_TYPE": "dos",
        }
        self.assertEqual("dos", baseparser.detect_partition_scheme(blockdev))

    def test_detect_partition_scheme__something_else(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "ID_PART_TABLE_TYPE": "foobar",
        }
        self.assertEqual(
            "unsupported", baseparser.detect_partition_scheme(blockdev))

    def test_detect_partition_scheme__ldm(self):
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "ID_PART_TABLE_TYPE": "dos",
        }
        with mock.patch.object(baseparser, "looks_like_ldm_disk",
                               return_value=True):
            self.assertEqual(
                "unsupported", baseparser.detect_partition_scheme(blockdev))

    def test_detect_partition_scheme__partition_at_offset_zero(self):
        # LP: #2093314
        blockdev = {
            "DEVNAME": "/dev/sda",
            "DEVTYPE": "disk",
            "ID_PART_TABLE_TYPE": "dos",
            "partitiontable": {
                "label": "dos",
                "partitions": [
                    {"node": "/dev/sda1", "start": 0, "size": 10303640},
                ]
            }
        }
        self.assertEqual(
            "unsupported", baseparser.detect_partition_scheme(blockdev))


def _get_data(datafile):
    data = util.load_file('tests/data/%s' % datafile)
    jdata = json.loads(data)
    return jdata.get('storage') if 'storage' in jdata else jdata


class TestBcacheParser(CiTestCase):

    def setUp(self):
        super(TestBcacheParser, self).setUp()
        self.probe_data = {
            'bcache': {
                'backing': {
                    self.random_string(): {
                        'blockdev': self.random_string(),
                        'superblock': {},
                    },
                },
                'caching': {
                    self.random_string(): {
                        'blockdev': self.random_string(),
                        'superblock': {},
                    },
                },
            },
            'blockdev': {self.random_string(): {}},
        }

    def test_bcache_parse(self):
        """ BcacheParser initializes class_data, backing, caching attrs."""
        bcachep = BcacheParser(self.probe_data)
        self.assertDictEqual(self.probe_data, bcachep.probe_data)
        self.assertDictEqual(self.probe_data['bcache'],
                             bcachep.class_data)
        self.assertDictEqual(self.probe_data['bcache']['backing'],
                             bcachep.backing)
        self.assertDictEqual(self.probe_data['bcache']['caching'],
                             bcachep.caching)

    def test_bcache_parse_tolerates_missing_blockdev_data(self):
        """ BcacheParser  ValueError on missing 'blockdev' dict."""
        del self.probe_data['blockdev']
        b = BcacheParser(self.probe_data)
        (configs, errors) = b.parse()
        self.assertEqual([], configs)
        self.assertEqual([], errors)

    @skipUnlessJsonSchema()
    def test_bcache_parse_extracts_bcache(self):
        """ BcacheParser extracts bcache config from diglett.json data. """
        probe_data = _get_data('probert_storage_diglett.json')
        bcachep = BcacheParser(probe_data)
        (configs, errors) = bcachep.parse()
        self.assertEqual([], errors)
        self.assertEqual(1, len(configs))
        expected_config = {
            'type': 'bcache',
            'id': 'disk-bcache0',
            'name': 'bcache0',
            'path': '/dev/bcache0',
            'backing_device': 'partition-sda3',
            'cache_device': 'partition-nvme0n1p1',
            'cache_mode': 'writeback',
        }
        self.assertDictEqual(expected_config, configs[0])

    @skipUnlessJsonSchema()
    def test_bcache_parse_extracts_bcache_backing_only(self):
        """ BcacheParser extracts bcache config w/ backing device only. """
        probe_data = _get_data('probert_storage_diglett.json')
        probe_data['bcache']['caching'] = {}
        bcachep = BcacheParser(probe_data)
        (configs, errors) = bcachep.parse()
        self.assertEqual([], errors)
        self.assertEqual(1, len(configs))
        expected_config = {
            'type': 'bcache',
            'id': 'disk-bcache0',
            'name': 'bcache0',
            'path': '/dev/bcache0',
            'backing_device': 'partition-sda3',
            'cache_mode': 'writeback',
        }
        self.assertDictEqual(expected_config, configs[0])

    @skipUnlessJsonSchema()
    def test_bcache_parse_ignores_bcache_cache_only(self):
        """ BcacheParser ignores cache device only. """
        probe_data = _get_data('probert_storage_diglett.json')
        probe_data['bcache']['backing'] = {}
        bcachep = BcacheParser(probe_data)
        (configs, errors) = bcachep.parse()
        self.assertEqual([], errors)
        self.assertEqual(0, len(configs))


class TestBlockdevParser(CiTestCase):

    def setUp(self):
        super(TestBlockdevParser, self).setUp()
        self.probe_data = _get_data('probert_storage_diglett.json')
        self.bdevp = BlockdevParser(self.probe_data)

    def test_blockdev_parse(self):
        """ BlockdevParser 'blockdev_data' on instance matches input. """
        self.assertDictEqual(self.probe_data['blockdev'],
                             self.bdevp.blockdev_data)

    # XXX: Parameterize me
    def test_blockdev_ptable_uuid_flag(self):
        """ BlockdevParser maps ptable UUIDs to boot flags. """
        boot_guids = ['C12A7328-F81F-11D2-BA4B-00A0C93EC93B',
                      'c12a7328-f81f-11d2-ba4b-00a0c93ec93b']
        expected_flag = 'boot'
        for guid in boot_guids:
            self.assertEqual(expected_flag, ptable_part_type_to_flag(guid))

    # XXX: Parameterize me
    def test_blockdev_ptable_uuid_flag_invalid(self):
        """ BlockdevParser returns None for invalid uuids. """
        for invalid in [None, '', {}, []]:
            self.assertEqual(None, ptable_part_type_to_flag(invalid))

    # XXX: Parameterize me
    def test_blockdev_ptable_uuid_flag_unknown_uuid(self):
        """ BlockdevParser returns None for unknown uuids. """
        for unknown in [self.random_string(), self.random_string()]:
            self.assertEqual(None, ptable_part_type_to_flag(unknown))

    def test_get_unique_ids(self):
        """ BlockdevParser extracts uniq udev ID_ values. """
        expected_ids = {'wwn': '0x3001438034e549a0',
                        'serial': '33001438034e549a0'}
        blockdev = self.bdevp.blockdev_data['/dev/sda1']
        self.assertDictEqual(expected_ids,
                             self.bdevp.get_unique_ids(blockdev))

    def test_get_unique_ids_ignores_empty_wwn_values(self):
        """ BlockdevParser skips invalid ID_WWN_* values. """
        self.bdevp.blockdev_data['/dev/sda'] = {
            'DEVTYPE': 'disk',
            'DEVNAME': '/dev/sda',
            'ID_SERIAL': 'Corsair_Force_GS_1785234921906',
            'ID_SERIAL_SHORT': '1785234921906',
            'ID_WWN': '0x0000000000000000',
            'ID_WWN_WITH_EXTENSION': '0x0000000000000000',
        }
        blockdev = self.bdevp.blockdev_data['/dev/sda']
        expected_ids = {'serial': 'Corsair_Force_GS_1785234921906'}
        self.assertEqual(expected_ids,
                         self.bdevp.get_unique_ids(blockdev))

    def test_get_unique_ids_ignores_unrecognised_wwn_values(self):
        """ BlockdevParser skips ID_WWN_* values the schema rejects. """
        self.bdevp.blockdev_data['/dev/sda'] = {
            'DEVTYPE': 'disk',
            'DEVNAME': '/dev/sda',
            'ID_SERIAL': '3600224806509d192d362bf93d8cd70ed',
            'ID_WWN': '600224806509d192',
            'ID_WWN_WITH_EXTENSION': '600224806509d192d362bf93d8cd70ed',
        }
        blockdev = self.bdevp.blockdev_data['/dev/sda']
        expected_ids = {'serial': '3600224806509d192d362bf93d8cd70ed'}
        self.assertEqual(expected_ids,
                         self.bdevp.get_unique_ids(blockdev))

    def test_get_unique_ids_falls_back_to_recognised_wwn(self):
        """ BlockdevParser uses ID_WWN if ID_WWN_WITH_EXTENSION is bad. """
        self.bdevp.blockdev_data['/dev/sda'] = {
            'DEVTYPE': 'disk',
            'DEVNAME': '/dev/sda',
            'ID_WWN': '0x600224806509d192',
            'ID_WWN_WITH_EXTENSION': 'naa.600224806509d192d362bf93d8cd70ed',
        }
        blockdev = self.bdevp.blockdev_data['/dev/sda']
        expected_ids = {'wwn': '0x600224806509d192'}
        self.assertEqual(expected_ids,
                         self.bdevp.get_unique_ids(blockdev))

    def test_get_unique_ids_ignores_empty_serial_values(self):
        """ BlockdevParser skips invalid ID_SERIAL_* values. """
        self.bdevp.blockdev_data['/dev/sda'] = {
            'DEVTYPE': 'disk',
            'DEVNAME': '/dev/sda',
            'ID_SERIAL': '                      ',
            'ID_SERIAL_SHORT': 'My Serial is My PassPort',
        }
        blockdev = self.bdevp.blockdev_data['/dev/sda']
        expected_ids = {'serial': 'My Serial is My PassPort'}
        self.assertEqual(expected_ids,
                         self.bdevp.get_unique_ids(blockdev))

    def test_partition_parent_devname(self):
        """ BlockdevParser calculate partition parent name. """
        expected_parent = '/dev/sda'
        blockdev = self.bdevp.blockdev_data['/dev/sda1']
        self.assertEqual(expected_parent,
                         self.bdevp.partition_parent_devname(blockdev))

    def test_partition_parent_devname_exception_non_partition(self):
        """ BlockdevParser raises ValueError if DEVTYPE is not partition."""
        blockdev = self.bdevp.blockdev_data['/dev/bcache0']
        with self.assertRaises(ValueError):
            self.bdevp.partition_parent_devname(blockdev)

    def test_blockdev_asdict_disk(self):
        """ BlockdevParser creates dictionary of DEVTYPE=disk. """

        blockdev = self.bdevp.blockdev_data['/dev/sda']
        expected_dict = {
            'id': 'disk-sda',
            'type': 'disk',
            'wwn': '0x3001438034e549a0',
            'serial': '33001438034e549a0',
            'path': '/dev/sda',
            'ptable': 'gpt',
        }
        self.assertDictEqual(expected_dict,
                             self.bdevp.asdict(blockdev))

    def test_blockdev_asdict_partition(self):
        """ BlockdevParser creates dictionary of DEVTYPE=partition. """

        blockdev = self.bdevp.blockdev_data['/dev/sda1']
        expected_dict = {
            'id': 'partition-sda1',
            'type': 'partition',
            'device': 'disk-sda',
            'path': '/dev/sda1',
            'number': 1,
            'offset': 1048576,
            'size': 499122176,
            'flag': 'linux',
            'partition_type': '0fc63daf-8483-4772-8e79-3d69d8477de4',
            'uuid': '6347e694-3680-481f-b3b9-f13090855467',
        }
        self.assertDictEqual(expected_dict,
                             self.bdevp.asdict(blockdev))

    def test_blockdev_asdict_partition_omits_invalid_uuid(self):
        """ BlockdevParser omits a GPT partition uuid the schema rejects. """
        blockdev = self.bdevp.blockdev_data['/dev/sda1']
        valid = '6347e694-3680-481f-b3b9-f13090855467'
        for invalid in ['XXXXXXX-01', valid.upper(), valid + '-01',
                        'x' + valid]:
            blockdev['ID_PART_ENTRY_UUID'] = invalid
            entry = self.bdevp.asdict(blockdev)
            self.assertNotIn('uuid', entry, invalid)
            self.assertEqual('partition-sda1', entry['id'])

    def test_blockdev_asdict_partition_with_name(self):
        """ BlockdevParser creates dictionary of DEVTYPE=partition. """

        blockdev = self.bdevp.blockdev_data['/dev/nvme0n1p2']
        expected_dict = {
            'id': 'partition-nvme0n1p2',
            'type': 'partition',
            'device': 'disk-nvme0n1',
            'path': '/dev/nvme0n1p2',
            'number': 2,
            'offset': 234375168 * 512,
            'size': 419430400 * 512,
            'flag': 'linux',
            'partition_name': 'Linux filesystem',
            'partition_type': '0fc63daf-8483-4772-8e79-3d69d8477de4',
            'uuid': '789835f9-0ca5-451a-af2d-d642934d83a6',
        }
        self.assertDictEqual(expected_dict,
                             self.bdevp.asdict(blockdev))

    def test_blockdev_asdict_partition_with_non_ascii_names(self):
        """ BlockdevParser creates dictionary of DEVTYPE=partition. """
        self.probe_data = _get_data(
           'probert_storage_non_ascii_partnames.json')
        self.bdevp = BlockdevParser(self.probe_data)

        blockdev = self.bdevp.blockdev_data['/dev/vda3']

        expected_names = {
            # Disk vda
            '/dev/vda1': 'Partition Système EFI',
            '/dev/vda2': 'Partition Réservée Microsoft',
            '/dev/vda3': 'Partition de Données',
            '/dev/vda4': None,
            # Disk vdb
            '/dev/vdb1': 'EFI 시스템 파티션',
            '/dev/vdb2': '우분투 24.04',
            '/dev/vdb3': '리눅스 스왑 파티션',
        }

        for devpath, expected_name in expected_names.items():
            blockdev = self.bdevp.blockdev_data[devpath]
            pdict = self.bdevp.asdict(blockdev)
            if expected_name is not None:
                self.assertEqual(expected_name, pdict['partition_name'])
            else:
                self.assertNotIn('partition_name', pdict)

    # XXX: Parameterize me
    def test_blockdev_asdict_not_disk_or_partition(self):
        """ BlockdevParser ignores DEVTYPE not in 'disk, partition'. """
        test_value = {'DEVTYPE': self.random_string()}
        self.assertEqual(None, self.bdevp.asdict(test_value))

    # XXX: Parameterize me
    def test_blockdev_asdict_ignores_floppy(self):
        """ BlockdevParser ignores MAJOR=2 Floppy. """
        test_value = {'DEVTYPE': 'disk', 'MAJOR': '2'}
        self.assertEqual(None, self.bdevp.asdict(test_value))

    # XXX: Parameterize me
    def test_blockdev_asdict_ignores_cdrom(self):
        """ BlockdevParser ignores MAJOR=11 CDROM. """
        test_value = {'DEVTYPE': 'disk', 'MAJOR': '11'}
        self.assertEqual(None, self.bdevp.asdict(test_value))

    def test_blockdev_asdict_ignores_zero_start_value(self):
        """ BlockdevParser ignores partition with zero start value."""
        self.bdevp.blockdev_data['/dev/vda'] = {
            'DEVTYPE': 'disk',
            'DEVNAME': '/dev/vda',
        }
        test_value = {
            'DEVTYPE': 'partition',
            'MAJOR': "252",
            'DEVNAME': '/dev/vda1',
            "DEVPATH":
                "/devices/pci0000:00/0000:00:04.0/virtio0/block/vda/vda1",
            "ID_PART_ENTRY_TYPE": "0x0",
            'attrs': {'partition': "1", 'size': "784334848", 'start': "0"}}

        expected_dict = {
            'id': 'partition-vda1',
            'type': 'partition',
            'device': 'disk-vda',
            'path': '/dev/vda1',
            'number': 1,
            'size': 784334848,
            'partition_type': '0x0',
        }
        self.assertDictEqual(expected_dict, self.bdevp.asdict(test_value))

    # XXX: Parameterize me
    def test_blockdev_to_id_raises_valueerror_on_empty_name(self):
        test_value = {'DEVTYPE': 'disk', 'DEVNAME': '', 'DEVPATH': 'foobar'}
        with self.assertRaises(ValueError):
            self.bdevp.blockdev_to_id(test_value)

    # XXX: Parameterize me
    def test_blockdev_to_id_raises_valueerror_on_empty_devtype(self):
        test_value = {'DEVTYPE': '', 'DEVNAME': '/dev/bar',
                      'DEVPATH': 'foobar'}
        with self.assertRaises(ValueError):
            self.bdevp.blockdev_to_id(test_value)

    # XXX: Parameterize me
    def test_blockdev_to_id_raises_valueerror_on_missing_name(self):
        test_value = {'DEVTYPE': 'disk', 'DEVPATH': 'foobar'}
        with self.assertRaises(ValueError):
            self.bdevp.blockdev_to_id(test_value)

    # XXX: Parameterize me
    def test_blockdev_to_id_raises_valueerror_on_missing_devtype(self):
        test_value = {'DEVNAME': '/dev/bar', 'DEVPATH': 'foobar'}
        with self.assertRaises(ValueError):
            self.bdevp.blockdev_to_id(test_value)

    # XXX: Parameterize me
    def test_blockdev_detects_extended_partitions(self):
        self.probe_data = _get_data('probert_storage_lvm.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/vda2']
        base_expected_dict = {
            'id': 'partition-vda2',
            'type': 'partition',
            'path': '/dev/vda2',
            'device': 'disk-vda',
            'number': 2,
            'offset': 3222274048,
            'size': 5370806272,
            'flag': 'extended',
        }
        for ext_part_entry in ['0xf', '0x5', '0x85', '0xc5']:
            blockdev['ID_PART_ENTRY_TYPE'] = ext_part_entry
            expected_dict = base_expected_dict.copy()
            expected_dict['partition_type'] = ext_part_entry
            self.assertDictEqual(expected_dict,
                                 self.bdevp.asdict(blockdev))

    def test_blockdev_detects_logical_partitions(self):
        self.probe_data = _get_data('probert_storage_lvm.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/vda5']
        expected_dict = {
            'id': 'partition-vda5',
            'type': 'partition',
            'device': 'disk-vda',
            'path': '/dev/vda5',
            'number': 5,
            'offset': 3223322624,
            'size': 2147483648,
            'flag': 'logical',
            'partition_type': '0x83',
        }
        self.assertDictEqual(expected_dict,
                             self.bdevp.asdict(blockdev))

    def test_blockdev_detects_dos_bootable_flag(self):
        self.probe_data = _get_data(
            'probert_storage_msdos_mbr_extended_v2.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/vdb1']
        expected_dict = {
            'id': 'partition-vdb1',
            'type': 'partition',
            'device': 'disk-vdb',
            'path': '/dev/vdb1',
            'number': 1,
            'offset': 1048576,
            'size': 536870912,
            'flag': 'boot',
            'partition_type': '0xb',
        }
        self.assertDictEqual(expected_dict,
                             self.bdevp.asdict(blockdev))

    def test_blockdev_detects_dos_bootable_flag_on_logical_partitions(self):
        self.probe_data = _get_data('probert_storage_lvm.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/vda5']
        blockdev['ID_PART_ENTRY_FLAGS'] = '0x80'
        expected_dict = {
            'id': 'partition-vda5',
            'type': 'partition',
            'device': 'disk-vda',
            'path': '/dev/vda5',
            'number': 5,
            'offset': 3223322624,
            'size': 2147483648,
            'flag': 'boot',
            'partition_type': '0x83',
        }
        self.assertDictEqual(expected_dict,
                             self.bdevp.asdict(blockdev))

    def test_blockdev_asdict_disk_omits_ptable_if_none_present(self):
        blockdev = self.bdevp.blockdev_data['/dev/sda']
        del blockdev['ID_PART_TABLE_TYPE']
        expected_dict = {
            'id': 'disk-sda',
            'type': 'disk',
            'wwn': '0x3001438034e549a0',
            'serial': '33001438034e549a0',
            'path': '/dev/sda',
        }
        self.assertDictEqual(expected_dict,
                             self.bdevp.asdict(blockdev))

    def test_blockdev_asdict_disk_marks_unknown_ptable_as_unspported(self):
        blockdev = self.bdevp.blockdev_data['/dev/sda']
        expected_dict = {
            'id': 'disk-sda',
            'type': 'disk',
            'wwn': '0x3001438034e549a0',
            'serial': '33001438034e549a0',
            'ptable': 'unsupported',
            'path': '/dev/sda',
        }
        for invalid in ['mac', 'PMBR']:
            blockdev['ID_PART_TABLE_TYPE'] = invalid
            self.assertDictEqual(expected_dict,
                                 self.bdevp.asdict(blockdev))

    def test_blockdev_asdict_ldm_disk(self):
        '''Ensure that parsing this blockdev returns "unsupported" as the
           ptable. '''
        self.probe_data = _get_data('probert_storage_ldm.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/sda']
        expected_dict = {
            'id': 'disk-sda',
            'type': 'disk',
            'wwn': '0x5000039fdcf04730',
            'serial': 'TOSHIBA_HDWD110_999E6AZFS',
            'ptable': 'unsupported',
            'path': '/dev/sda',
        }
        self.assertDictEqual(expected_dict, self.bdevp.asdict(blockdev))

    def test_blockdev_asdict_ldm_partition_not_in_ptable(self):
        '''Ensure that parsing this blockdev returns usable data even though
           sda5 does not exist in sda's ptable. Previously, this code would
           raise:
             RuntimeError: "Couldn't find partition entry in table"
        '''
        self.probe_data = _get_data('probert_storage_ldm.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/sda5']
        expected_dict = {
            'id': 'partition-sda5',
            'type': 'partition',
            'device': 'disk-sda',
            'path': '/dev/sda5',
            'number': 5,
            'offset': 904945664 * 512,
            'size': 536869863424,
        }
        self.assertDictEqual(expected_dict, self.bdevp.asdict(blockdev))

    def test_blockdev_multipath_disk(self):
        self.probe_data = _get_data('probert_storage_multipath.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/dm-0']
        expected_dict = {
            'id': 'mpath-disk-mpatha',
            'multipath': 'mpatha',
            'path': '/dev/dm-0',
            'ptable': 'gpt',
            'type': 'disk',
            'wwn': '0x0000000000000064',
            }
        self.assertDictEqual(expected_dict, self.bdevp.asdict(blockdev))

    def test_blockdev_multipath_partition(self):
        self.probe_data = _get_data('probert_storage_multipath.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/dm-2']
        expected_dict = {
            'device': 'mpath-disk-mpatha',
            'path': '/dev/dm-2',
            'flag': 'linux',
            'id': 'mpath-partition-mpatha-part2',
            'multipath': 'mpatha',
            'number': 2,
            'offset': 2097152,
            'size': 10734272512,
            'type': 'partition',
            'partition_type': '0fc63daf-8483-4772-8e79-3d69d8477de4',
            'uuid': '760493ac-7945-44c5-a6bd-58fcd6632ea7',
            }
        self.assertDictEqual(expected_dict, self.bdevp.asdict(blockdev))

    @skipUnlessJsonSchema()
    def test_blockdev_skips_underlying_disks_and_partitions(self):
        self.probe_data = _get_data('probert_storage_multipath.json')
        self.bdevp = BlockdevParser(self.probe_data)
        configs = self.bdevp.parse()[0]
        config_paths = {c.get('path') for c in configs}
        self.assertNotIn('/dev/sda', config_paths)

    def test_blockdev_finds_multipath_id_from_dm_uuid(self):
        self.probe_data = _get_data('probert_storage_zlp6.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/dm-2']
        result = self.bdevp.blockdev_to_id(blockdev)
        self.assertEqual(
            'mpath-disk-36005076306ffd6b60000000000002406', result)

    def test_blockdev_detects_dasd_device_id_and_vtoc_ptable(self):
        self.probe_data = _get_data('probert_storage_dasd.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/dasdd']
        expected_dict = {
            'device_id': '0.0.1544',
            'id': 'disk-dasdd',
            'path': '/dev/dasdd',
            'ptable': 'vtoc',
            'serial': '0X1544',
            'type': 'disk'}
        self.assertDictEqual(expected_dict, self.bdevp.asdict(blockdev))

    def test_blockdev_detects_dasd_device_id_and_unformatted_no_ptable(self):
        self.probe_data = _get_data('probert_storage_dasd.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/dasde']
        expected_dict = {
            'device_id': '0.0.2520',
            'id': 'disk-dasde',
            'path': '/dev/dasde',
            'type': 'disk'}
        self.assertDictEqual(expected_dict, self.bdevp.asdict(blockdev))

    def test_blockdev_asdict_4k_sector_size(self):
        """ existing part on 4k logical sector size disk with size 5000 MiB """
        self.probe_data = _get_data('probert_storage_4ksectors.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/sda1']
        actual = self.bdevp.asdict(blockdev)
        self.assertEqual(5000 << 20, actual['size'])

    def test_blockdev_partition_from_imsm(self):
        """
        partition uuid should exist in absence of ID_PART_TABLE_TYPE in
        partition
        """
        self.probe_data = _get_data('probert_storage_imsm_with_parts.json')
        self.bdevp = BlockdevParser(self.probe_data)
        blockdev = self.bdevp.blockdev_data['/dev/md126p2']
        expected_dict = {
            'device': 'raid-md126',
            'flag': 'msftres',
            'id': 'raid-md126p2',
            'number': 2,
            'offset': 1128267776,
            'partition_type': 'e3c9e316-0b5c-4db8-817d-f92df00215ae',
            'path': '/dev/md126p2',
            'size': 12884901888,
            'type': 'partition',
            'uuid': 'a32ba6c7-9650-4a1d-bb71-2772395f2737'}
        self.assertDictEqual(expected_dict, self.bdevp.asdict(blockdev))


class TestFilesystemParser(CiTestCase):

    def setUp(self):
        super(TestFilesystemParser, self).setUp()
        self.probe_data = _get_data('probert_storage_diglett.json')
        self.fsp = FilesystemParser(self.probe_data)

    def test_filesystem_parser(self):
        """ FilesystemParser 'class_data' on instance matches input. """
        self.assertDictEqual(self.probe_data['filesystem'],
                             self.fsp.class_data)

    def test_filesystem_parser_blockdev_data(self):
        """ FilesystemParser has blockdev_data attr matches input. """
        self.assertDictEqual(self.probe_data['blockdev'],
                             self.fsp.blockdev_data)

    @skipUnlessJsonSchema()
    def test_filesystem_parser_ignores_fs_without_blockdev(self):
        """ FilesystemParser ignores fsdata from unknown block devices."""
        # add filesystem data for a device not in blockdev_data
        blockdev = self.random_string()
        fs = {'TYPE': 'ext4', 'USAGE': 'filesystem'}
        self.fsp.class_data = {blockdev: fs}
        self.assertNotIn(blockdev, self.fsp.blockdev_data)
        expected_error = (
            "No probe data found for blockdev %s for fs: %s" % (blockdev, fs))
        self.assertEqual(([], [expected_error]), self.fsp.parse())

    def test_filesystem_parser_asdict(self):
        """ FilesystemParse returns expected dictionary for probe data."""
        blockdev = '/dev/bcache0'
        expected_dict = {
            'id': 'format-bcache0',
            'type': 'format',
            'volume': 'bcache0',
            'uuid': '45354276-e0c0-4bf6-9083-f130b89411cc',
            'fstype': 'ext4',
        }
        fs_data = self.fsp.class_data[blockdev]

        self.assertIn(blockdev, self.fsp.blockdev_data)
        self.assertIn(blockdev, self.fsp.class_data)
        self.assertDictEqual(expected_dict,
                             self.fsp.asdict('bcache0', fs_data))


class TestLvmParser(CiTestCase):

    def setUp(self):
        super(TestLvmParser, self).setUp()
        self.probe_data = _get_data('probert_storage_lvm.json')
        self.lvmp = LvmParser(self.probe_data)

    def test_lvm_parser(self):
        """ LvmParser 'class_data' on instance matches input. """
        self.assertDictEqual(self.probe_data['lvm'],
                             self.lvmp.class_data)

    def test_lvm_parser_blockdev_data(self):
        """ LvmParser has blockdev_data attr matches input. """
        self.assertDictEqual(self.probe_data['blockdev'],
                             self.lvmp.blockdev_data)

    def test_lvm_parser_lvm_partition_asdict(self):
        """ LvmParser returns expected dict for known lvm partition."""
        lv_name = "ubuntu-vg/my-storage"
        lv_config = self.lvmp.class_data['logical_volumes'][lv_name]
        expected_dict = {
            'type': 'lvm_partition',
            'name': 'my-storage',
            'path': '/dev/dm-2',
            'id': 'lvm-partition-my-storage',
            'size': '1073741824B',
            'volgroup': 'lvm-volgroup-ubuntu-vg',
        }
        self.assertDictEqual(
            expected_dict, self.lvmp.lvm_partition_asdict(lv_name, lv_config))

    def test_lvm_parser_lvm_volgroup_asdict(self):
        """ LvmParser returns expected dict for known lvm volgroup."""
        vg_name = "vg1"
        lv_config = self.lvmp.class_data['volume_groups'][vg_name]
        expected_dict = {
            'type': 'lvm_volgroup',
            'name': 'vg1',
            'id': 'lvm-volgroup-vg1',
            'devices': ['partition-vda5', 'partition-vda6'],
        }
        self.assertDictEqual(
            expected_dict, self.lvmp.lvm_volgroup_asdict(vg_name, lv_config))

    @skipUnlessJsonSchema()
    def test_lvm_parser_parses_all_lvs_vgs(self):
        """ LvmParser returns expected dicts for known lvm probe data."""
        configs, errors = self.lvmp.parse()
        self.assertEqual(5, len(configs))
        self.assertEqual(0, len(errors))

    @skipUnlessJsonSchema()
    def test_lvm_parser_parse__vg_with_no_lv(self):
        # Remove the logical_volumes key, to match what probert does when no LV
        # is present.
        del self.probe_data["lvm"]["logical_volumes"]
        lvmp = LvmParser(self.probe_data)

        configs, errors = lvmp.parse()

        self.assertFalse(errors)
        self.assertEqual(2, len(configs))


class TestRaidParser(CiTestCase):

    def _load(self, fname):
        probe_data = _get_data(fname)
        return RaidParser(probe_data), probe_data

    def test_raid_parser(self):
        """ RaidParser 'class_data' on instance matches input. """
        raidp, probe_data = self._load('probert_storage_mdadm_bcache.json')
        self.assertDictEqual(probe_data['raid'], raidp.class_data)

    def test_raid_asdict(self):
        """ RaidParser converts known raid_data to expected dict. """
        devname = "/dev/md0"
        expected_dict = {
            'type': 'raid',
            'id': 'raid-md0',
            'name': 'md0',
            'path': '/dev/md0',
            'metadata': '1.2',
            'raidlevel': 'raid5',
            'devices': ['disk-vde', 'disk-vdf', 'disk-vdg'],
            'spare_devices': [],
        }
        raidp, _ = self._load('probert_storage_mdadm_bcache.json')
        raid_data = raidp.class_data[devname]
        self.assertDictEqual(expected_dict, raidp.asdict(raid_data))

    @skipUnlessJsonSchema()
    def test_raid_parser_parses_all_lvs_vgs(self):
        """ RaidParser returns expected dicts for known raid probe data."""
        raidp, _ = self._load('probert_storage_mdadm_bcache.json')
        configs, errors = raidp.parse()
        self.assertEqual(1, len(configs))
        self.assertEqual(0, len(errors))

    def test_imsm_container(self):
        raidp, probe_data = self._load('probert_storage_imsm.json')
        container_raid_data = probe_data['raid']['/dev/md127']
        container_expected = {
            'type': 'raid',
            'id': 'raid-md127',
            'name': 'md127',
            'path': '/dev/md127',
            'metadata': 'imsm',
            'raidlevel': 'container',
            'devices': ['disk-nvme0n1', 'disk-nvme1n1'],
            'spare_devices': [],
            }
        self.assertEqual(container_expected, raidp.asdict(container_raid_data))

    def test_imsm_volume(self):
        raidp, probe_data = self._load('probert_storage_imsm.json')
        container_raid_data = probe_data['raid']['/dev/md126']
        container_expected = {
            'type': 'raid',
            'id': 'raid-md126',
            'name': 'md126',
            'path': '/dev/md126',
            'raidlevel': 'raid0',
            'container': 'raid-md127',
            }
        self.assertEqual(container_expected, raidp.asdict(container_raid_data))


class TestDasdParser(CiTestCase):

    def setUp(self):
        super(TestDasdParser, self).setUp()
        self.probe_data = _get_data('probert_storage_dasd.json')
        self.dasd = DasdParser(self.probe_data)

    def test_dasd_parser(self):
        """ DasdParser 'class_data' on instance matches input. """
        self.assertDictEqual(self.probe_data['dasd'],
                             self.dasd.class_data)

    def test_dasd_asdict(self):
        """ DasdParser converts known dasd_data to expected dict. """
        expected_dict = {
            'type': 'dasd',
            'id': 'dasd-dasda',
            'device_id': '0.0.1522',
            'blocksize': 4096,
            'mode': 'quick',
            'disk_layout': 'cdl',
        }
        dasd_data = self.dasd.class_data["/dev/dasda"]
        self.assertDictEqual(expected_dict, self.dasd.asdict(dasd_data))

    def test_dasd_includes_ECKD(self):
        """ DasdParser converts known dasd_data to expected dict. """
        expected_dict = {
            'type': 'dasd',
            'id': 'dasd-dasda',
            'device_id': '0.0.1522',
            'blocksize': 4096,
            'mode': 'quick',
            'disk_layout': 'cdl',
        }
        dasd_data = self.dasd.class_data["/dev/dasda"]
        dasd_data['type'] = "ECKD"
        self.assertDictEqual(expected_dict, self.dasd.asdict(dasd_data))

    def test_dasd_skips_FBA(self):
        """ DasdParser skips FBA dasds. """
        dasd_data = self.dasd.class_data["/dev/dasda"]
        dasd_data['type'] = "FBA"
        self.assertIsNone(self.dasd.asdict(dasd_data))

    def test_dasd_skips_virt(self):
        """ DasdParser skips virt dasds. """
        dasd_data = self.dasd.class_data["/dev/dasda"]
        dasd_data['type'] = "virt"
        self.assertIsNone(self.dasd.asdict(dasd_data))

    @skipUnlessJsonSchema()
    def test_dasd_parser_parses_all_dasd_devs(self):
        """ DasdParser returns expected dicts for known dasd probe data."""
        configs, errors = self.dasd.parse()
        self.assertEqual(5, len(configs))
        self.assertEqual(0, len(errors))

    @skipUnlessJsonSchema()
    def test_dasd_parser_skips_virt_FBA(self):
        """ DasdParser returns expected dicts for known dasd probe data."""
        self.dasd.class_data["/dev/dasda"]['type'] = "FBA"
        self.dasd.class_data["/dev/dasdb"]['type'] = "virt"
        configs, errors = self.dasd.parse()
        self.assertEqual(3, len(configs))
        self.assertEqual(0, len(errors))


class TestDmCryptParser(CiTestCase):

    def setUp(self):
        super(TestDmCryptParser, self).setUp()
        self.probe_data = _get_data('probert_storage_dmcrypt.json')
        self.dmcrypt = DmcryptParser(self.probe_data)

    def test_dmcrypt_parser(self):
        """ DmcryptParser 'class_data' on instance matches input. """
        self.assertDictEqual(self.probe_data['dmcrypt'],
                             self.dmcrypt.class_data)

    def test_dmcrypt_asdict(self):
        """ DmcryptParser converts known dmcrypt_data to expected dict. """
        devname = "dmcrypt0"
        expected_dict = {
            'type': 'dm_crypt',
            'id': 'dmcrypt-dmcrypt0',
            'dm_name': devname,
            'path': '/dev/dm-2',
            'key': '',
            'volume': 'lvm-partition-lv3',
        }
        dmcrypt_data = self.dmcrypt.class_data[devname]
        self.assertDictEqual(expected_dict, self.dmcrypt.asdict(dmcrypt_data))

    @skipUnlessJsonSchema()
    def test_dmcrypt_parser_parses_all_crypt_devs(self):
        """ DmcryptParser returns expected dicts for known crypt probe data."""
        configs, errors = self.dmcrypt.parse()
        self.assertEqual(1, len(configs))
        self.assertEqual(0, len(errors))


class TestMountParser(CiTestCase):

    def setUp(self):
        super(TestMountParser, self).setUp()
        self.probe_data = _get_data('probert_storage_diglett.json')
        self.mountp = MountParser(self.probe_data)

    def test_mount_parser(self):
        """ MountParser 'class_data' on instance matches input. """
        self.assertEqual(self.probe_data['mount'],
                         self.mountp.class_data)

    def test_mount_asdict(self):
        source_mount = {
            'fstype': 'ext4',
            'options': 'rw,relatime',
            'source': '/dev/bcache0',
            'target': '/'
        }
        expected_dict = {
            'type': 'mount',
            'id': 'mount-disk-bcache0',
            'path': '/',
            'device': 'format-disk-bcache0'
        }
        self.assertDictEqual(expected_dict, self.mountp.asdict(source_mount))

    @skipUnlessJsonSchema()
    def test_mount_parser_parses_all_blockdev_mounts(self):
        """ MountParser returns expected dicts for known mount probe data."""
        configs, errors = self.mountp.parse()
        self.assertEqual(4, len(configs))
        self.assertEqual(0, len(errors))

    @skipUnlessJsonSchema()
    def test_mount_ignore_ventoy(self):
        probe_data = _get_data('probert_storage_ventoy.json')
        mountp = MountParser(probe_data)
        with self.assertLogs(SCLogger, level='WARN') as warn:
            configs, errors = mountp.parse()
        self.assertEqual(0, len(configs))
        self.assertEqual(0, len(errors))
        self.assertIn('ignoring mount for device /dev/dm-1',
                      [record.getMessage() for record in warn.records])


class TestZfsParser(CiTestCase):

    def setUp(self):
        super(TestZfsParser, self).setUp()
        self.probe_data = _get_data('probert_storage_zfs.json')
        self.zfsp = ZfsParser(self.probe_data)

    def test_zfs_parser(self):
        """ ZfsParser 'class_data' on instance matches input. """
        self.assertEqual(self.probe_data['zfs'],
                         self.zfsp.class_data)

    def test_zfs_get_local_ds_properties(self):
        """ ZfsParser extracts non-default properties from zfs datasets. """
        zpool = 'rpool'
        dataset = 'rpool'
        expected_properties = {
            'atime': 'off',
            'canmount': 'off',
            'mountpoint': '/',
        }

        zpool_data = self.zfsp.class_data['zpools'][zpool]['datasets'][dataset]
        self.assertDictEqual(expected_properties,
                             self.zfsp.get_local_ds_properties(zpool_data))

    def test_zfs_zpool_asdict(self):
        """ ZfsParser extracts expected dict from zpool data. """
        zpool = 'rpool'
        expected_zpool = {
            'type': 'zpool',
            'id': 'zpool-partition-vda1-rpool',
            'pool': 'rpool',
            'vdevs': ['partition-vda1'],
        }

        zpool_data = self.zfsp.class_data['zpools'][zpool]
        self.assertDictEqual(expected_zpool,
                             self.zfsp.zpool_asdict(zpool, zpool_data))

    def test_zfs_zfs_asdict(self):
        """ ZfsParser extracts expected dict from zfs dataset data. """
        dataset = 'rpool/ROOT/zfsroot'
        zpool_entry = {
            'type': 'zpool',
            'id': 'zpool-partition-vda1-rpool',
            'pool': 'rpool',
            'vdevs': ['partition-vda1'],
        }
        ds_props = {
                'canmount': 'noauto',
                'mountpoint': '/',
        }
        expected_zfs = {
            'type': 'zfs',
            'id': 'zfs-rpool-ROOT-zfsroot',
            'pool': 'zpool-partition-vda1-rpool',
            'volume': '/ROOT/zfsroot',
            'properties': ds_props,
        }
        self.assertDictEqual(
            expected_zfs, self.zfsp.zfs_asdict(dataset, ds_props, zpool_entry))

    @skipUnlessJsonSchema()
    def test_zfs_parser_parses_all_blockdev_mounts(self):
        """ ZfsParser returns expected dicts for known zfs probe data."""
        configs, errors = self.zfsp.parse()
        self.assertEqual(5, len(configs))
        self.assertEqual(0, len(errors))
        zpools = [cfg for cfg in configs if cfg['type'] == 'zpool']
        zfs = [cfg for cfg in configs if cfg['type'] == 'zfs']
        self.assertEqual(1, len(zpools))
        self.assertEqual(4, len(zfs))


class TestExtractStorageConfig(CiTestCase):

    def setUp(self):
        super(TestExtractStorageConfig, self).setUp()
        self.probe_data = _get_data('live-iso.json')

    @skipUnlessJsonSchema()
    def test_live_iso(self):
        """ verify live-iso extracted storage-config finds target disk. """
        extracted = storage_config.extract_storage_config(self.probe_data)
        self.assertEqual(
            {'storage': {'version': 2,
                         'config': [{'id': 'disk-sda', 'path': '/dev/sda',
                                     'serial': 'QEMU_HARDDISK_QM00001',
                                     'type': 'disk'}]}}, extracted)

    @skipUnlessJsonSchema()
    def test_probe_handles_missing_keys(self):
        """ verify extract handles missing probe_data keys """
        for missing_key in self.probe_data.keys():
            probe_data = copy.deepcopy(self.probe_data)
            del probe_data[missing_key]
            extracted = storage_config.extract_storage_config(probe_data)
            if missing_key != 'blockdev':
                self.assertEqual(
                    {'storage':
                        {'version': 2,
                         'config': [{'id': 'disk-sda', 'path': '/dev/sda',
                                     'serial': 'QEMU_HARDDISK_QM00001',
                                     'type': 'disk'}]}}, extracted)
            else:
                # empty config without blockdev data
                self.assertEqual({'storage': {'config': [], 'version': 2}},
                                 extracted)

    @skipUnlessJsonSchema()
    def test_find_raid_partition(self):
        """ verify probed raid partitions are found. """
        self.probe_data = _get_data('probert_storage_raid1_partitions.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        config = extracted['storage']['config']
        raids = [cfg for cfg in config if cfg['type'] == 'raid']
        raid_partitions = [cfg for cfg in config
                           if cfg['type'] == 'partition' and
                           cfg['id'].startswith('raid')]
        self.assertEqual(1, len(raids))
        self.assertEqual(1, len(raid_partitions))
        self.assertEqual({'id': 'raid-md1', 'type': 'raid', 'metadata': '1.2',
                          'raidlevel': 'raid1', 'name': 'md1',
                          'path': '/dev/md1',
                          'ptable': 'gpt',
                          'devices': ['partition-vdb1', 'partition-vdc1'],
                          'spare_devices': []}, raids[0])
        self.assertEqual({
            'id': 'raid-md1p1',
            'type': 'partition',
            'path': '/dev/md1p1',
            'size': 4285530112,
            'flag': 'linux',
            'number': 1,
            'partition_type': '0fc63daf-8483-4772-8e79-3d69d8477de4',
            'device': 'raid-md1',
            'offset': 1048576,
            'uuid': '5b3f90c0-2432-45c1-98e2-6e9e6649430e'},
            raid_partitions[0])

    @skipUnlessJsonSchema()
    def test_find_extended_partition(self):
        """ finds extended partition and set flag in config """
        self.probe_data = _get_data('probert_storage_msdos_mbr_extended.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        config = extracted['storage']['config']
        partitions = [cfg for cfg in config if cfg['type'] == 'partition']
        extended = [part for part in partitions if part['flag'] == 'extended']
        self.assertEqual(1, len(extended))

    @skipUnlessJsonSchema()
    def test_blockdev_detects_nvme_multipath_devices(self):
        self.probe_data = _get_data('probert_storage_nvme_multipath.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        config = extracted['storage']['config']
        disks = [cfg for cfg in config if cfg['type'] == 'disk']
        expected_dict = {
            'id': 'disk-nvme0n1',
            'path': '/dev/nvme0n1',
            'ptable': 'gpt',
            'serial': 'SAMSUNG MZPLL3T2HAJQ-00005_S4CCNE0M300015',
            'type': 'disk',
            'wwn': 'eui.344343304d3000150025384500000004',
            'nvme_controller': 'nvme-controller-nvme0',
        }
        self.assertEqual(1, len(disks))
        self.assertEqual(expected_dict, disks[0])

    @skipUnlessJsonSchema()
    def test_blockdev_detects_nvme_uuid(self):
        self.probe_data = _get_data('probert_storage_nvme_uuid.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        config = extracted['storage']['config']
        disks = [cfg for cfg in config if cfg['type'] == 'disk']
        expected_dict = {
            'id': 'disk-nvme0n1',
            'path': '/dev/nvme0n1',
            'ptable': 'gpt',
            'serial': 'SAMSUNG MZPLL3T2HAJQ-00005_S4CCNE0M300015',
            'type': 'disk',
            'wwn': 'uuid.344343304d3000150025384500000004',
            'nvme_controller': 'nvme-controller-nvme0',
        }
        self.assertEqual(1, len(disks))
        self.assertEqual(expected_dict, disks[0])

    @skipUnlessJsonSchema()
    def test_blockdev_multipath(self):
        self.probe_data = _get_data('probert_storage_zlp6.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        config = extracted['storage']['config']
        disks = [cfg for cfg in config if cfg['type'] == 'disk']
        expected_count = len([
            1 for bd_name, bd_data in self.probe_data['blockdev'].items()
            if bd_data.get('DM_UUID', '').startswith('mpath-')
            or bd_name.startswith('/dev/dasd') and bd_data['DEVTYPE'] == 'disk'
            ])
        self.assertEqual(expected_count, len(disks))

    @skipUnlessJsonSchema()
    def test_blockdev_skips_invalid_wwn(self):
        self.probe_data = _get_data('probert_storage_bogus_wwn.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        config = extracted['storage']['config']
        disks = [cfg for cfg in config
                 if cfg['type'] == 'disk' and cfg['path'] == '/dev/sda']
        expected_dict = {
            'id': 'disk-sda',
            'path': '/dev/sda',
            'ptable': 'gpt',
            'serial': 'Corsair_Force_GS_13207907000097410026',
            'type': 'disk',
        }
        self.assertEqual(1, len(disks))
        self.assertEqual(expected_dict, disks[0])

    @skipUnlessJsonSchema()
    def test_blockdev_partition_at_offset_zero(self):
        # LP: #2093314 - /dev/sdc is a USB stick with an ISO image written to
        # it. Its first partition starts at offset 0.
        self.probe_data = _get_data('probert_storage_bogus_wwn.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        config = extracted['storage']['config']
        disks = [cfg for cfg in config
                 if cfg['type'] == 'disk' and cfg['path'] == '/dev/sdc']
        self.assertEqual(1, len(disks))
        self.assertEqual('unsupported', disks[0]['ptable'])

    @skipUnlessJsonSchema()
    def test_arbitrary_fstype_if_preserve_true(self):
        self.probe_data = _get_data('probert_storage_win10_bitlocker.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        configs = extracted['storage']['config']
        format = [cfg for cfg in configs if cfg.get('type') == 'format']
        bitlocker = [entry for entry in format
                     if entry.get('id') == 'format-partition-sda3']
        expected_dict = {
            'id': 'format-partition-sda3',
            'type': 'format',
            'volume': 'partition-sda3',
            'fstype': 'BitLocker',
            'preserve': True,
        }
        self.assertEqual(1, len(bitlocker))
        self.assertEqual(expected_dict, bitlocker[0])

    @skipUnlessJsonSchema()
    def test_booted_using_ventoy(self):
        # Make sure we ignore the ventoy DM device and partitions
        self.probe_data = _get_data('probert_storage_ventoy.json')
        extracted = storage_config.extract_storage_config(self.probe_data)
        config = extracted['storage']['config']
        for disk in [cfg for cfg in config if cfg['type'] == 'disk']:
            self.assertNotEqual(disk['path'], '/dev/mapper/ventoy')
            self.assertNotEqual(disk['path'], '/dev/dm-1')
        for part in [cfg for cfg in config if cfg['type'] == 'partition']:
            self.assertFalse(
                    part['path'].startswith('/dev/mapper/ventoy-part'))


class TestSelectConfigs(CiTestCase):
    def test_basic(self):
        id0 = {'a': 1, 'b': 2}
        id1 = {'a': 1, 'c': 3}
        sc = {'id0': id0, 'id1': id1}

        self.assertEqual([id0, id1], select_configs(sc, a=1))

    def test_not_found(self):
        id0 = {'a': 1, 'b': 2}
        id1 = {'a': 1, 'c': 3}
        sc = {'id0': id0, 'id1': id1}

        self.assertEqual([], select_configs(sc, a=4))

    def test_multi_criteria(self):
        id0 = {'a': 1, 'b': 2}
        id1 = {'a': 1, 'c': 3}
        sc = {'id0': id0, 'id1': id1}

        self.assertEqual([id0], select_configs(sc, a=1, b=2))


class TestExtractStorageConfigInvalidIds(CiTestCase):
    """ An unusable optional identifier must not drop a disk or partition
        and leave the items that depend on it dangling. """

    def _probe_data(self):
        disk = {
            'DEVNAME': '/dev/sda',
            'DEVPATH': ('/devices/pci0000:00/0000:00:01.1/ata1/host0/'
                        'target0:0:0/0:0:0:0/block/sda'),
            'DEVTYPE': 'disk',
            'MAJOR': '8',
            'MINOR': '0',
            'ID_SERIAL': 'SERIAL123',
            'ID_PART_TABLE_TYPE': 'gpt',
            'attrs': {'size': '107374182400', 'ro': '0'},
            'partitiontable': {
                'label': 'gpt',
                'id': '5d2ac2ec-8e1c-4bcb-9c4d-6e8b3c2b9d0e',
                'device': '/dev/sda',
                'unit': 'sectors',
                'firstlba': 34,
                'lastlba': 209715166,
                'partitions': [{
                    'node': '/dev/sda1',
                    'start': 2048,
                    'size': 209713119,
                    'type': '0FC63DAF-8483-4772-8E79-3D69D8477DE4',
                    'uuid': '4D2C9D1D-02AD-41DC-BFAD-F10FE81F4A2D',
                }],
            },
        }
        part = {
            'DEVNAME': '/dev/sda1',
            'DEVPATH': ('/devices/pci0000:00/0000:00:01.1/ata1/host0/'
                        'target0:0:0/0:0:0:0/block/sda/sda1'),
            'DEVTYPE': 'partition',
            'MAJOR': '8',
            'MINOR': '1',
            'ID_PART_ENTRY_SCHEME': 'gpt',
            'ID_PART_ENTRY_UUID': '4d2c9d1d-02ad-41dc-bfad-f10fe81f4a2d',
            'ID_PART_ENTRY_TYPE': '0fc63daf-8483-4772-8e79-3d69d8477de4',
            'attrs': {'size': '107373116928', 'ro': '0',
                      'partition': '1', 'start': '2048'},
        }
        return {
            'blockdev': {'/dev/sda': disk, '/dev/sda1': part},
            'filesystem': {
                '/dev/sda1': {
                    'TYPE': 'ext4',
                    'USAGE': 'filesystem',
                    'UUID': 'b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e',
                },
            },
            'mount': [
                {'source': '/dev/sda1', 'target': '/', 'fstype': 'ext4',
                 'options': 'rw,relatime'},
            ],
        }

    def _extract_ids(self, probe_data):
        # Use the default (non-strict) mode the installer uses: before the
        # fix this raised "Invalid dep_id (partition-sda1) not in storage
        # config" while merging.
        extracted = storage_config.extract_storage_config(probe_data)
        return {cfg['id']: cfg for cfg in extracted['storage']['config']}

    @skipUnlessJsonSchema()
    def test_partition_with_invalid_uuid_keeps_dependants(self):
        """ LP: #2083924: a non-standard GPT PARTUUID is ignored. """
        probe_data = self._probe_data()
        probe_data['blockdev']['/dev/sda1']['ID_PART_ENTRY_UUID'] = (
            'XXXXXXX-01')
        config = self._extract_ids(probe_data)
        self.assertCountEqual(
            ['disk-sda', 'partition-sda1', 'format-partition-sda1',
             'mount-partition-sda1'], config.keys())
        self.assertNotIn('uuid', config['partition-sda1'])

    @skipUnlessJsonSchema()
    def test_disk_with_unrecognised_wwn_keeps_dependants(self):
        """ A wwn the schema rejects is ignored, not the whole disk. """
        probe_data = self._probe_data()
        probe_data['blockdev']['/dev/sda']['ID_WWN'] = (
            '3600224806509d192d362bf93d8cd70ed')
        config = self._extract_ids(probe_data)
        self.assertCountEqual(
            ['disk-sda', 'partition-sda1', 'format-partition-sda1',
             'mount-partition-sda1'], config.keys())
        self.assertNotIn('wwn', config['disk-sda'])
        self.assertEqual('SERIAL123', config['disk-sda']['serial'])

    @skipUnlessJsonSchema()
    def test_disk_with_valid_wwn_unchanged(self):
        probe_data = self._probe_data()
        probe_data['blockdev']['/dev/sda']['ID_WWN'] = '0x5000c500a1b2c3d4'
        config = self._extract_ids(probe_data)
        self.assertEqual('0x5000c500a1b2c3d4', config['disk-sda']['wwn'])

    @skipUnlessJsonSchema()
    def test_partition_with_valid_uuid_unchanged(self):
        config = self._extract_ids(self._probe_data())
        self.assertEqual('4d2c9d1d-02ad-41dc-bfad-f10fe81f4a2d',
                         config['partition-sda1']['uuid'])


# vi: ts=4 expandtab syntax=python
