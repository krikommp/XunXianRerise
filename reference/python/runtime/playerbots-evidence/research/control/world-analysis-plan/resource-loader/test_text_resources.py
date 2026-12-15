import hashlib
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from text_resources import decode_text, load_refresh, load_script, load_tsv, parse_text_resource


HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[4]


class TextResourceTests(unittest.TestCase):
    def test_encoding_and_embedded_nul(self):
        body = "层号\t名\r\n1\t数据\0\r\n"
        for codec in ("gb18030", "utf-8-sig", "utf-16"):
            with self.subTest(codec=codec):
                raw = body.encode(codec)
                self.assertEqual(decode_text(raw).text, body)
                self.assertEqual(load_tsv(raw).records[1].cells[1], "数据\0")
                summary = parse_text_resource("dynamicmb", "example.txt", raw)
                self.assertEqual((summary["status"], summary["nul_count"]), ("partial", 1))
        with self.assertRaises(UnicodeError):
            decode_text(b"\xff")

    def test_script_directives(self):
        raw = (b'/* #include "ghost" */\r\n#include \\'
               b'\r\n"../..//inc/globaldef.h" // a literal path\r\n'
               b'// comment\\\r\n#include "hidden"\r\n'
               b'#if MAYBE\r\n# include <local.h>;\r\n#endif\r\n#include NAME\r\n')
        script = load_script("worldevent_script/test/example.c", raw)
        self.assertEqual([(d.line, d.candidate) for d in script.includes],
                         [(2, "inc/globaldef.h"), (7, "worldevent_script/test/local.h"), (9, None)])
        self.assertEqual(script.text.encode("ascii"), raw)

    def test_tsv_records_and_quoted_fields(self):
        doc = load_tsv(b'id\ttext\t\r\n1\t"a\r\nb"\t\r\n\r\n')
        self.assertEqual([r.cells for r in doc.records], [("id", "text", ""), ("1", "a\r\nb", ""), ()])
        self.assertEqual([(r.first_line, r.last_line) for r in doc.records], [(1, 1), (2, 3), (4, 4)])
        with self.assertRaisesRegex(ValueError, "invalid TSV record"):
            load_tsv(b'id\ttext\n1\t"bad')

    def test_duplicate_refresh_keys_and_short_rows(self):
        raw = ("刷新ID\t脚本别名\t角色ID\t最小刷新时间\t最大刷新时间\t玩家影响\t数量\t基准入口点\r\n"
               "3\ta\t5\r\n3\tb\t6\t\r\n?\t备注\r\n").encode("gb18030")
        path = "server/area_refresh/example.txt"
        table = load_refresh(path, raw)
        self.assertEqual([r.cells for r in table.by_id[3]], [("3", "a", "5"), ("3", "b", "6", "")])
        self.assertEqual(table.unkeyed_lines, (4,))
        self.assertEqual(parse_text_resource("mb", path, raw)["status"], "partial")
        unrelated = "区域ID\t欢迎动作\n1\t2".encode("gb18030")
        self.assertEqual(parse_text_resource("mb", "server/area_refresh/welcome.txt", unrelated)["kind"], "tsv")

    def test_historical_refresh_and_archived_script(self):
        # Use the same data inputs as the catalog. Original game libraries are
        # neither imported nor loaded by the text and package readers.
        sys.path[:0] = [str(RUNTIME), str(HERE.parent / "batch1-table-reader")]
        from read_table import directory
        from dpk_lib import Dpk

        historical = RUNTIME / "version-check/server-mb.dpk"
        archive = RUNTIME.parent / "服务端/xunxian.tar.gz"
        if not historical.is_file() or not archive.is_file():
            self.skipTest("local resource snapshots unavailable")
        pack = Dpk(historical)
        entries = directory(pack)
        for path, expected_digest, kind, count, row_values in [
            ("server/area_refresh/nhx_hshd.txt",
             "17046915a8bbed70b66dcdf7d012c25af9c3acd945147de36ff35ca301262e80",
             "npc-refresh", 47, ("1274", "1", "nhx_hshd_hxqingaodaye")),
            ("server/still_refresh/nhx_yyg_xtt.txt",
             "81db3064552b3bd39f8817063cc4f6eb2b18f944e1fecb076b77905592d70089",
             "still-refresh", 3, ("7", "71", "yyg_langyuanxianpa")),
        ]:
            with self.subTest(path=path):
                raw = pack.extract(entries[path])
                self.assertEqual(hashlib.sha256(raw).hexdigest(), expected_digest)
                table = load_refresh(path, raw)
                self.assertEqual((table.kind, len(table.by_id)), (kind, count))
                line = table.by_id[1][0]
                self.assertEqual(line.first_line, 2)
                self.assertEqual(tuple(line.cells[col] for col in (2, 6, 7)), row_values)

        script_path = "worldevent_script/we_duikang/m_duoqi_afterskillaward.c"
        bundle = "home/xxserver-snapshot/payload/runtime/xx/shm/TTYGZS/script.dpk"
        with tempfile.TemporaryDirectory() as tmp, tarfile.open(archive, "r|gz") as tar:
            for member in tar:
                if member.name == bundle and member.isfile():
                    path = Path(tmp) / "script.dpk"
                    with tar.extractfile(member) as file:
                        path.write_bytes(file.read())
                    scripts = Dpk(path)
                    raw = scripts.extract(directory(scripts)[script_path])
                    break
            else:
                self.fail(f"missing archive member {bundle}")
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "452ea0bba9d14058dd6344a5c6349f25044d6a76b49ed4bee5da790cb72a165d")
        script = load_script(script_path, raw)
        self.assertEqual([(i.line, i.candidate) for i in script.includes],
                         [(17, "inc/globaldef.h"), (18, "inc/senddef.h"),
                          (19, "worldevent_script/we_duikang/we_duikang.h")])


if __name__ == "__main__":
    unittest.main()
