import io
import json
import unittest

from database_schema import CHUNK, _physical_lines, read_dump_tables


class DatabaseSchemaTest(unittest.TestCase):
    def test_table_metadata_skips_rows_defaults_and_routine_ddl(self):
        dump = io.BytesIO(b"""USE `db`;
CREATE TABLE `parent` (
  `id` int(11) unsigned NOT NULL AUTO_INCREMENT,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=100;
CREATE TABLE `child` (
  `label` varchar(30) DEFAULT 'sample-default',
  `id` int(11) NOT NULL,
  UNIQUE KEY `idx` (`label`(8),`id`),
  CONSTRAINT `parent_id` FOREIGN KEY (`id`) REFERENCES `parent` (`id`)
) ENGINE=InnoDB;
INSERT INTO `child` VALUES ('sample-row',1);
DELIMITER ;;
CREATE PROCEDURE p()
BEGIN
CREATE TABLE `scratch` LIKE `parent`;
END ;;
DELIMITER ;
""")
        parent, child = read_dump_tables(dump)
        self.assertEqual(parent["columns"], [{"name": "id", "type": "int", "type_parameters": [11],
                                               "nullable": False, "unsigned": True, "auto_increment": True}])
        self.assertEqual([row["prefix"] for row in child["indexes"][0]["columns"]], [8, None])
        self.assertEqual(child["foreign_keys"][0]["referenced_table"], "parent")
        serialized = json.dumps([parent, child])
        for value in ("sample-default", "sample-row", "scratch", "100"):
            self.assertNotIn(value, serialized)

    def test_incomplete_and_duplicate_definitions_fail_without_text(self):
        with self.assertRaisesRegex(ValueError, "ended within"):
            list(read_dump_tables(io.BytesIO(b"USE `db`;\nCREATE TABLE `t` (\n")))
        sql = b"USE `db`;\nCREATE TABLE `t` (\n  `id` int\n);\nCREATE TABLE `t` (\n"
        with self.assertRaisesRegex(ValueError, "repeated table definition"):
            list(read_dump_tables(io.BytesIO(sql)))

    def test_oversized_data_statement_preserves_next_physical_line(self):
        dump = b"INSERT INTO `t` VALUES ('" + b"a" * (CHUNK * 2) + b"');\nUSE `db`;\n"
        self.assertEqual(list(_physical_lines(io.BytesIO(dump))), [b"", b"USE `db`;\n"])
