import unittest

from table_export import export_tables
from test_scene_catalog import FixtureResources


class ExportTests(unittest.TestCase):
    def test_export_keeps_multiline_source_rows_and_duplicate_order_across_members(self):
        resources = FixtureResources("")
        resources.files.update({
            ("mb", "index_list.txt"): b"header\nTest\t7\ta*b*missing\t0\t1\t0\t0*1\n",
            ("mb", "a.txt"): b"key\tdesc\n007\t\"one\ntwo\"\t\n\n",
            ("mb", "b.txt"): b"key\tdesc\n7\t  second  \n",
        })
        _, table, prefix, first, blank, following_prefix, second, footer = export_tables(resources, "mb", [7])
        self.assertEqual(table["status"], "partial")
        self.assertEqual(table["duplicate_keys"], [7])
        self.assertEqual([member["status"] for member in table["requested_members"]], ["present", "present", "missing"])
        self.assertEqual((first["line_start"], first["line_end"], first["cells"]), (2, 3, ("007", "one\ntwo", "")))
        self.assertEqual((first["key_raw"], second["key_raw"], second["cells"]), ("007", "7", ("7", "  second  ")))
        self.assertEqual([(row["member_order"], row["ordinal"], row["key_status"]) for row in (first, second)],
                         [(0, 0, "duplicate"), (1, 1, "duplicate")])
        self.assertEqual((prefix["source_ordinal"], following_prefix["source_ordinal"], blank["line_start"]), (0, 0, 4))
        self.assertEqual((footer["prefix_records"], footer["blank_records"], footer["data_records"]), (2, 1, 2))
