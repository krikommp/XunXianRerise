import unittest
from unittest.mock import patch

from test_scene_catalog import FixtureResources
from world_data import WorldData


class PassiveGroupTests(unittest.TestCase):
    def test_inclusive_ranges_sparse_rows_and_last_assignment(self):
        resources = FixtureResources("")
        group_types = "*".join(["3", "0", *(["3"] * 5), "4"])
        skill_types = "*".join(["3", "0", *(["3"] * 15), "0"])
        resources.files["mb", "index_list.txt"] = (
            f"header\ngroups\t1041\tgroups\t1\t1\t0\t{group_types}\n"
            f"skills\t1039\tskills\t1\t1\t0\t{skill_types}\n"
        ).encode("ascii")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        groups = [(30, "2*2147483647*ignored"), (40, "4*4"), (50, ""), (60, "4*2")]
        resources.files["mb", "groups.txt"] = ("header\n" + "".join(
            "\t".join(["group", str(group), *([""] * 5), interval]) + "\n" for group, interval in groups
        )).encode("ascii")
        skills = [("", 22), ("2", 77), ("4", 77), ("7", 0)]
        resources.files["mb", "skills.txt"] = ("header\n" + "".join(
            "\t".join(["skill", key, *([""] * 15), str(skill)]) + "\n" for key, skill in skills
        )).encode("ascii")

        world = WorldData.load(resources, (1041, 1039), ())
        with patch.object(resources, "read", side_effect=AssertionError("read after startup")):
            index = world.passive_groups
            result = index.summary()
            self.assertEqual(result["status"], "loaded")
            self.assertEqual(result["references"], 2_147_483_648)
            self.assertEqual(result["missing_references"], 2_147_483_643)
            self.assertEqual((result["writes"], result["overwrites"], result["zero_skill_ids"]), (4, 2, 1))
            self.assertEqual((result["empty_endpoints"], result["reversed_ranges"]), (1, 1))
            self.assertEqual((index.query(77)["group_id"], index.query(77)["record_key"]), (40, 4))
            self.assertEqual((index.query(22)["group_id"], index.query(22)["record_key"]), (50, 0))
            self.assertEqual(index.query(88)["status"], "skill_missing")


if __name__ == "__main__":
    unittest.main()
