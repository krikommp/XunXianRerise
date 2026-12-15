"""Unit tests for the standalone PixelScript preprocessor, parser, and VM."""

from types import SimpleNamespace
import unittest

from pixel_script_vm import (
    PixelScriptError,
    PixelScriptVM,
    ScriptString,
    ScriptVariant,
    WorldScriptHost,
    audit_host_api_coverage,
    audit_script_corpus,
    execute_script,
    parse_pixel_script,
    preprocess_script,
)


def _fake_tables(data):
    def get_table(table_id):
        rows = data[table_id]

        def get_row(key):
            if key not in rows:
                from table_loader import MissingRow
                raise MissingRow(f"missing {key}")
            return SimpleNamespace(line=key, cells=rows[key])

        return SimpleNamespace(row=get_row)

    return SimpleNamespace(table=get_table)


class PixelScriptVMTests(unittest.TestCase):
    def test_preprocessor_comments_macros_includes_and_conditions(self):
        files = {
            "inc/defs.h": (
                "#ifndef __DEFS_H__\n"
                "#define __DEFS_H__\n"
                "#define BASE 10\n"
                "#define DOUBLE_IT(x) ((x) * 2)\n"
                "#define NESTED BASE + 5\n"
                "#define URL \"http://keep//comment/*ok*/\"\n"
                "#endif\n"
            ),
            "sub/entry.c": (
                "// line comment\n"
                "/* block \n comment */\n"
                "#include \"../inc/defs.h\"\n"
                "#if defined(BASE) && BASE == 10\n"
                "#define MODE 1\n"
                "#else\n"
                "#define MODE 99\n"
                "#endif\n"
                "int test_fn() { string s = URL; return DOUBLE_IT(NESTED) + MODE; }\n"
            ),
        }
        pp = preprocess_script(files, "sub/entry.c")
        self.assertEqual(pp["included_files"], ["sub/entry.c", "inc/defs.h"])
        prog = parse_pixel_script(pp["source"])
        vm = PixelScriptVM(prog)
        self.assertEqual(vm.call("test_fn"), ((10 + 5) * 2) + 1)

    def test_enums_control_flow_and_angle_casts(self):
        src = """
        enum { E_NEG = -2, E_ZERO = 0, E_ONE, E_TWO };
        int compute(int mode, int val) {
            int acc = 0;
            for (int i = 0; i < 4; i++) {
                if (i == 1) continue;
                acc += i;
            }
            switch (mode) {
            case 1:
                acc += E_TWO;
                break;
            case 2:
                acc += 100;
            default:
                acc += <uint16>(val);
                break;
            }
            return acc + (E_NEG == -2 ? 10 : 0);
        }
        """
        vm = PixelScriptVM(parse_pixel_script(src))
        self.assertEqual(vm.call("compute", 1, 0), 5 + 2 + 10)
        self.assertEqual(vm.call("compute", 2, 0x10005), 5 + 100 + 5 + 10)

    def test_variant_string_and_washi_money_flow(self):
        files = {
            "c_washi_like.c": """
            #define Atb_Money 35
            #define Money_Line 481
            #define SubMoney_Flag 1
            #define SubMoney_Enable 999
            void Scn_Init(int iScnID, int iExcel) {
                G_AddTimerFunc1(NULL, "SetFlag", 10 * 60 * 25, iScnID);
            }
            void SetFlag(int iScnID) {
                UtilityData ud;
                if (!ud.CheckScn(iScnID)) return;
                CScnUnitS* p = ud.GetScnUnit();
                p->SetDWordTemp(SubMoney_Flag, SubMoney_Enable);
            }
            void SubMoney(int iScnID, int iPlayerGID) {
                UtilityData ud;
                if (!ud.CheckScn(iScnID)) return;
                if (!ud.TryPlayerGID(iPlayerGID)) return;
                if (!ud.CheckLine(define, Money_Line)) return;
                CScnUnitS* pScn = ud.GetScnUnit();
                CPlayerDataMngS* pPM = ud.GetPlayerMng();
                SExcelLine* pLine = ud.GetLine();
                if (pScn->GetDWordTemp(SubMoney_Flag) != SubMoney_Enable) return;
                int need = pLine->SafeGetInt(1, true);
                int max_m = pPM->GetAtb(Atb_Money) + pPM->GetAtb(PlayerAtb_BoundMoney);
                if (max_m >= need) {
                    pPM->SubMoney(-need, G_IntToInt64(0), 1062, 79, "", 1);
                    g_pScriptMng->OutputMsg(196, 0, 11, ud.GetPlayerGID(), need);
                } else {
                    pPM->ChgSvr(pPM->GetAtb(59));
                    G_AddTimerFunc3(NULL, "Out", 50, 198, iPlayerGID, need);
                }
            }
            """
        }
        tables = _fake_tables({23: {481: ["note", "500"]}})
        slot_box = {}
        host = WorldScriptHost(
            tables,
            scenes={71: {"scene_excel_id": 71, "temp_state": slot_box}},
            players={
                10: {"atbs": {35: 600, 59: 1}},
                11: {"atbs": {35: 100, 59: 2}},
            },
            current_script_key="c_washi",
        )
        init_res = execute_script(files, "c_washi_like.c", "Scn_Init", [71, 71], host=host)
        self.assertEqual(init_res["effects"]["timers"][0]["delay_steps"], 15000)

        execute_script(files, "c_washi_like.c", "SetFlag", [71], host=host)
        self.assertEqual(slot_box[1], 999)

        paid = execute_script(files, "c_washi_like.c", "SubMoney", [71, 10], host=host)
        self.assertEqual(paid["effects"]["money_ops"][0]["delta"], -500)
        self.assertEqual(paid["effects"]["messages"][-1]["talk_id"], 196)

        poor = execute_script(files, "c_washi_like.c", "SubMoney", [71, 11], host=host)
        self.assertEqual(poor["effects"]["server_changes"][-1], {"player_gid": 11, "target_server_index": 2})
        self.assertEqual(poor["effects"]["timers"][-1]["args"], [198, 11, 500])

    def test_duoqi_variant_string_and_reset_portal(self):
        files = {
            "duoqi.c": """
            #define StateID_HavedFlag 40236
            variant& GetPlayerInfo(CScnUnitS* pScnUnit, int iGID) {
                variant& vScn = pScnUnit->GetVariant();
                variant& map = vScn.ref(1);
                if (!map.has(iGID)) {
                    variant p;
                    p.set(0, iGID);
                    p.set(1, 0);
                    map.set(iGID, p);
                }
                return map.ref(iGID);
            }
            void Skill_Trigger(int iScnID, int iSrcChaID) {
                UtilityData ud;
                if (!ud.TryScnCha(iScnID, iSrcChaID)) return;
                CScnUnitS* pScn = ud.GetScnUnit();
                if (!ud.TryPlayerGID(ud.GetChaMng()->GetPlayerGID())) return;
                CPlayerDataMngS* pPM = ud.GetPlayerMng();
                CStateMngBase* pSt = pPM->GetStateMng();
                if (pSt == NULL || pSt->GetStateGroup(<uint16>(StateID_HavedFlag)) == NULL) return;
                SExcelLine* pLine = G_GetExcelLine(1693, pPM->GetAtb(21));
                int sz = pLine->GetArraySize(1);
                int idx = -1;
                for (int i = 0; i < sz; i++) {
                    if (pPM->GetAreaExcelID() == pLine->SafeGetArrayInt(1, i, false)) { idx = i; break; }
                }
                if (idx < 0) return;
                int sc = pLine->SafeGetArrayInt(3, idx, false);
                pScn->SetDWordTemp(54, pScn->GetDWordTemp(54) + sc);
                pSt->DelStateGroupByGroupID(StateID_HavedFlag);
                variant& info = GetPlayerInfo(pScn, pPM->GetGID());
                info.set(1, info.get(1).to_int() + sc);
                string s;
                s = "1552, DQ, ";
                s += pPM->GetAreaExcelID();
                s += ", ";
                s += sc;
                G_OutputScriptChaLog(pPM, s.c_str());

                CScnObjMngS* pObj = ud.GetObjMng();
                CServerCha* pPl = pObj->GetFirstPlayerCha();
                while (pPl != NULL) {
                    SAreaPos Pos;
                    string pt = "fuhuo0";
                    pt += (pPl->GetChaDataMng()->GetAtb(21) - 200);
                    if (pScn->Script_GetPortal(pt.c_str(), Pos)) {
                        pPl->SetMoveStatus(6, Pos.fX, Pos.fZ, Pos.qwAreaID, 0.0f, 0.0f);
                    }
                    pPl = pObj->GetNextPlayerCha();
                }
            }
            """
        }
        tables = _fake_tables({1693: {201: ["blue", "3580*3581", "10*11", "40*180"]}})
        shared_var = ScriptVariant()
        host = WorldScriptHost(
            tables,
            scenes={71: {
                "scene_excel_id": 71,
                "temp_state": {},
                "variant": shared_var,
                "portals": {"fuhuo01": {"x": 12.5, "z": 34.5, "area_id": 9001}},
            }},
            players={100: {"scene_id": 71, "atbs": {21: 201}, "area_excel_id": 3581, "states": {40236}}},
            cha_to_player={500: 100},
        )
        res = execute_script(files, "duoqi.c", "Skill_Trigger", [71, 500], host=host)
        self.assertEqual(res["effects"]["scene_slots"][71][54], 180)
        self.assertEqual(res["effects"]["state_deletions"], [40236])
        self.assertEqual(res["effects"]["cha_logs"][0]["text"], "1552, DQ, 3581, 180")
        self.assertEqual(res["effects"]["moves"][0]["area_id"], 9001)
        self.assertEqual(shared_var.ref(1).ref(100).get(1).to_int(), 180)

    def test_scoped_enum_chained_cast_arrays_and_ctor_init(self):
        src = """
        enum Table_id { eTbl_first = 10, eTbl_scn_info };
        enum AdjustType { eNone, eSplit };
        int gArr[3] = { 1, 2, 3 };
        string run_all(int kind, int idx) {
            int local[4] = { 10, 20, };
            local[2] = gArr[idx];
            local[3] += Table_id::eTbl_scn_info;
            string s("zyt_men");
            s += local[2];
            switch (kind) {
            case AdjustType::eSplit:
                s += "-";
                s += local[3];
                break;
            }
            return s.c_str();
        }
        void move_player(CScnUnitS* pScn, int gid) {
            UtilityData ud;
            if (!ud.TryPlayerGID(gid)) return;
            <CServerCha*>(ud.GetPlayer())->SetMoveStatus(6, 1.5f, 2.5f, 99, 0.0f, 0.0f);
        }
        """
        host = WorldScriptHost(players={7: {"atbs": {}}})
        vm = PixelScriptVM(parse_pixel_script(src), host=host)
        self.assertEqual(vm.call("run_all", 1, 2), "zyt_men3-11")
        vm.call("move_player", None, 7)
        self.assertEqual(host.moves[0]["area_id"], 99)

    def test_audit_script_corpus_counts_valid_and_broken(self):
        corpus = {
            "inc/h.h": "#define VAL 42\n",
            "ok_a.c": '#include "inc/h.h"\nint a() { return VAL; }\nvoid b() {}\n',
            "broken.c": "int bad( { }\n",
        }
        report = audit_script_corpus(corpus)
        self.assertEqual(report["total_c_scripts"], 2)
        self.assertEqual(report["parsed_ok"], 1)
        self.assertEqual(report["parse_failed"], 1)
        self.assertEqual(report["total_functions"], 2)
        self.assertEqual(report["error_buckets"][0]["count"], 1)

    def test_top_host_globals_dialogs_state_add_and_foreach_callbacks(self):
        src = """
        void OnEachPlayer(int p1, int p2, int p3, CScnUnitS* pScn, CPlayerDataMngS* pPM) {
            pPM->SetDWordTemp(90, p1 + pPM->GetGID());
            pPM->GetStateMng()->AddStateGroup(16362, pPM->GetOnlyID(), 0);
            pPM->SendShowJm(100, p2, p3, 0);
        }
        int OnNpcEach(CScnUnitS* pScn, CNpcDataMngS* pNpc) {
            return pNpc->GetAtb(0);
        }
        int npc_dialogue_and_utils(int iScnID, int iNpcID, int iPlayerGID) {
            UtilityData ud;
            if (!ud.CheckScnNpc(iScnID, iNpcID)) return -1;
            if (!ud.CheckPlayerGID(iPlayerGID)) return -2;
            CScnUnitS* pScn = ud.GetScnUnit();
            G_ForEach_AllScnPlayerParameter(pScn, "OnEachPlayer", 7, 8, 9);
            G_ForEach_AllAliasNpc(pScn, "flag", "OnNpcEach");
            if (G_GetDynamicDefineInt(6) == 1) {
                g_pScriptMng->BeginDlg(5647, iNpcID);
                g_pScriptMng->AddSelDlg(5648, 5, "Accept");
                g_pScriptMng->EndDlg(iPlayerGID, 0);
                g_pScriptMng->EndTalk(iPlayerGID);
                ud.GetItemMng()->Script_AddItem(7779, 1, 1);
            }
            G_Printf("done %s", G_GetDefineStr(1));
            G_OutputErrorInt2("err", G_GetCurrentTime(), G_GetTickCount());
            G_AddTimerFunc4(NULL, "cb4", 25, 1, 2, 3, 4);
            G_RemTimerFunc(42);
            if (G_Strcmp(G_Itoa(123), "123") == 0 && G_IsInt64EqualInt64(99, 99)) {
                G_ChgScn(iPlayerGID, 80);
            }
            ud.GetPlayer()->SetDead(true);
            return ud.GetPlayer()->IsDead() ? 1 : 0;
        }
        """
        tables = _fake_tables({23: {1: ["k", "def_text"]}})
        dyn_tables = _fake_tables({22: {6: ["sw", "1"]}})
        host = WorldScriptHost(
            tables,
            dynamic_tables=dyn_tables,
            scenes={71: {"scene_excel_id": 71, "temp_state": {}}},
            players={101: {"scene_id": 71, "only_id": 999001, "atbs": {}, "x": 1.0, "z": 2.0}},
            npcs={501: {"scene_id": 71, "alias": "flag", "atbs": {0: 1984}}},
            current_time=1700000000,
            tick_count=55555,
        )
        vm = PixelScriptVM(parse_pixel_script(src), host=host)
        self.assertEqual(vm.call("npc_dialogue_and_utils", 71, 501, 101), 1)
        r = host.receipt()
        self.assertEqual(r["player_temp_writes"][0], {"player_gid": 101, "slot": 90, "value": 108, "width": 32})
        self.assertEqual(r["state_additions"][0]["group_id"], 16362)
        self.assertEqual(r["ui_packets"][0], {"player_gid": 101, "cmd": 100, "args": [8, 9, 0]})
        self.assertEqual(r["dialogs"][0]["selections"][0]["arg"], 5)
        self.assertEqual(r["dialogs"][1], {"action": "end_talk", "player_gid": 101})
        self.assertEqual(r["item_adds"][0]["item_id"], 7779)
        self.assertEqual(r["scene_changes"][0]["scene_excel_id"], 80)
        self.assertEqual(r["timer_removals"][0]["timer_id"], 42)
        self.assertEqual(r["error_logs"][0]["values"], [1700000000, 55555])

        cov = audit_host_api_coverage({"s.c": src})
        self.assertGreaterEqual(cov["global_calls"]["bound_rate_pct"], 100.0)
        self.assertGreaterEqual(cov["method_calls"]["bound_rate_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
