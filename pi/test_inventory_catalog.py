import tempfile
import unittest
from pathlib import Path
from inventory_catalog import InventoryCatalog, PAGE_BYTES, PAGE_ENTRIES, wire

class InventoryTests(unittest.TestCase):
    def test_bounded_pages_and_immutable_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = InventoryCatalog(str(Path(directory) / 'inventory.db'))
            original = catalog.begin()
            for i in range(1505):
                catalog.add(f'QA/nested/{i:04d}.pdf', size=i)
            catalog.add('empty', kind='directory', settled=True)
            catalog.add('échantillon.pdf', size=1)
            catalog.finish()
            count = 0
            for page in catalog.pages(original):
                self.assertLessEqual(len(page), PAGE_ENTRIES)
                self.assertLessEqual(len(wire(page)), PAGE_BYTES)
                count += len(page)
            self.assertEqual(count, 1509)
            with self.assertRaises(ValueError):
                catalog.add('late.pdf')
            for invalid in ('../bad', '/bad', 'a//b', 'a/./b', 'a\\b', 'a\x00b'):
                catalog.begin()
                with self.assertRaises(ValueError):
                    catalog.add(invalid)
                catalog.finish(False)
            self.assertEqual(catalog.db.execute('select count(*) from snapshots').fetchone()[0], 2)
            self.assertEqual(list(catalog.pages(original)), [])
            catalog.close()

if __name__ == '__main__':
    unittest.main()
