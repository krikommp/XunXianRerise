"""Pure-stdlib loopback UDP XCLS2 gateway server, GMS/World wire dispatcher, and UDP test client."""

from collections import deque
from dataclasses import dataclass, field, replace
import hashlib
import hmac
import math
import secrets
import selectors
import socket
import struct
import threading
import time
from typing import Any, Callable

import native_transport as nt
import rust_combat_state as combat_rules
from combat_state import (
    HealingTarget, HealingCycle, BufferedSkill, TrialCast, TrialImpact, SummonedSoldier, TrialApproach,
    SentryTarget, HeldTarget, SentryProjectile, SentryField, SentryTask, SentryFight,
)
from equipment_appearance import player_equipment_appearance
from equipment_runtime import EQUIP_BOX, flat_equipment_attributes, move_saved_equipment
from gateway_lobby import CAPTURED_LINE_LIST, FIXTURE_CAREER, FIXTURE_LEVEL, FIXTURE_MODEL, character_preview, fixture_player_data
from gateway_scene_script import SceneScriptState, TRIAL_QUEST, TUTORIAL_STEP, WELCOME_QUEST
from gateway_world_entry import (
    encode_character_create_followup,
    encode_equipment_appearance,
    encode_fight_status,
    encode_idle_movement,
    encode_load_data,
    encode_player_attribute,
    encode_player_bit_flag,
    encode_player_create,
    encode_scene_init,
    encode_scene_ui,
    encode_skill_start,
    encode_skill_stop,
    encode_target_skill_start,
    encode_sword_state,
    world_heading,
)
from inventory_runtime import move_saved_inventory
from item_use_runtime import PendingItemUse
from item_categories import ITEM_TABLE
from player_save_codec import (
    ITEM_POSITION_STRIDE, decode_player_save, player_save_for_client, read_player_attributes, read_player_bit_flags,
    read_player_skills, read_soldier_auto, update_soldier_auto, set_dead_area,
    relocate_player_save, update_player_attribute, update_player_attributes, update_player_bit_flags, update_player_dword_flags,
)
from read_table import parse_float, parse_int
from refresh_marker_navigation import trim_ground_path
from pixel_script_vm import PixelScriptError
from resident_world_clock import LOGIC_STEP_MS
from ride_skills import RideSeat, ride_rejection
from skill_runtime import GroundMotion, HitPosture, NpcGroundMotion, SkillFlight, SkillPursuit, SkillTiming, in_arc, method_heading, method_jump_distance, select_targets
from rust_position_worker import PositionCheckpoint, PositionWorkerError
from gateway_sight import nearby
from gateway_sight_sync import refresh_sight
from service_control_plane import (
    ControlPlaneProtocolError,
    ENTER_LINE_OPCODE,
    LOGIN_OPCODE,
    LOGOUT_OPCODE,
    OfflineControlPlane,
    RETURN_CHAR_SELECT_OPCODE,
    SELECT_CHAR_OPCODE,
)
from starter_inventory import AVATAR_TOGGLES, CAREER_TABLE, MODEL_TABLE, initialize_shortcuts, initialize_starter_inventory
from field_combat import (AttackAction, HealStateChange, NpcAnimation, NpcCastRange, SelfAction, SkillLink, ThreatSearch, drain_mana, percentage_hate,
                          periodic_loss, revive_at_portal)
from skill_catalog import AreaAction, AreaCast, BranchAction, BranchCast, ProjectileAction, SequenceCast, SkillSequence
from combat_units import ActiveUnit, LineShot, GroundAim, GROUND_SKILLS
from warrior_skills import DASHES, TAUNT, WAR_CRY, WARRIOR_SELF
from combat_revival import REVIVE_SKILLS, RevivalOffer
from combat_series import StageRelease
from ranged_skills import STATE_ONLY, apply_bolt_effect
from combat_effects import (CONTACT_EPSILON, AttributeStack, DispelCursor, FearWalk, ShieldBalance, StateDispel, blocks_cast, blocks_motion, breaks_on_hit, cleanse_effects, defensive_states,
                            damage_channels, skill_rejection, extra_hits, trait_excludes_skill, trait_rejection, incoming_bonus, live_effects, LossTimer, maximum_health, modifier, movement_factor, next_loss, npc_resistances,
                            player_physical_power, primary_rate_delta, primary_stat, replace_effect, resists_effect, resists_posture, state_duration)
from combat_critical import CriticalRoll, HealingRoll, npc_critical_resist
from soul_skills import SOUL_CHARMS, SOUL_SELF, SOUL_STATES, SOUL_AREAS, stance, SoulHealing
from tianjun_skills import BANNERS, Banner, GroundPulse, CharmFlight, health_bonus
from mirror_skills import MIRROR_ATTACKS, MIRROR_AREA, MIRROR_BUFFS, ThunderSeed
from wind_skills import WIND_ACTIONS, WindTrap
from scroll_skills import GhostField, SCROLL_ACTIONS
from fire_skills import FIRE_ACTIVATE, TIGER_SPELLS, GOURD_COVER
from combat_buffs import BUFF_METHODS
from ring_skills import RingFlight, RING_AREA, RING_PULL, RING_ROLL, RING_BLEED
from qimen_skills import ESCAPE, HOOK, SERPENT, fish_marked
from qimen_skills import WATER_ORB, WaterOrb, DETONATE, KING_STRIKE, can_order, SOLDIER_BUFFS, FAST_SUMMON, GUIDE, SOLDIER_HEAL, DIVINATION_FAMILY
from trial_combat import (
    BASIC_SKILLS, FURY_SKILL, GOURD_HEAL, HEAL_SKILLS, REGEN_SKILLS, Regeneration, LOOT_SKILL, MELEE_BASICS, RANGED_BASICS, RESOURCE_ERRORS,
    COMMAND_SKILL, GUARD_SKILL, SELF_SKILLS, STEP_SECONDS, SUMMON_SKILL, SUMMON_SKILLS, DISMISS_SKILL, SWORD_SKILL, as_f32,
    DODGE_SKILL, CHARGE_SKILL, RESONANCE_SKILL, ROOT_SKILL, FROST_SKILL,
    BURST_SKILL, SHADOW_SKILL, VIGOUR_SKILL, SWORD_SPENDERS,
    RUSH_SKILLS, ARRAY_SKILL, DASH_SKILL, Crystal, DamageCycle, SummonLink,
)


PENETRATION_GROUPS = frozenset((*range(12137, 12140), *range(12142, 12145), *range(12147, 12150)))


class GatewayProtocolError(nt.WireError):
    """Raised on gateway handshake rejection, close frame, or unexpected timeout."""

    def __init__(self, message: str, *, reason_code: int | None = None):
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class SocialAction:
    ends_at: float
    seed: int
    yaw: int
    viewers: frozenset[int]


@dataclass
class GatewayPeerSession:
    addr: tuple[str, int]
    server_slot: int
    client_id: int
    account: str
    account_id: int
    character_id: int
    character_name: str
    shared_key: bytes
    scene_id: int
    gzs_index: int
    pending_hello: bytes = b""
    pending_challenge: bytes = b""
    original_client: bool = False
    handshake_complete: bool = False
    tx_ciphers: dict[int, nt.NativeQuickCrypt] = field(default_factory=dict)
    rx_ciphers: dict[int, nt.NativeQuickCrypt] = field(default_factory=dict)
    receivers: dict[int, nt.SafeReceiver] = field(default_factory=dict)
    senders: dict[int, nt.SafeSender] = field(default_factory=dict)
    pending_tx_times: dict[tuple[int, int], float] = field(default_factory=dict)
    logged_in: bool = False
    selected_character_id: int | None = None
    selected_line_index: int | None = None
    line_selection_request: tuple[int, int | None] | None = None
    pending_start_tid: int | None = None
    in_world: bool = False
    moving: bool = False
    position_xyz: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    yaw: int = 0
    action_seed: int = 0
    fallback_xyz: tuple[float, float, float] | None = None
    rust_position: PositionCheckpoint | None = None
    saved_entry_blob: bytes | None = None
    revive_at: float | None = None
    revival_offer: RevivalOffer | None = None
    scene_script: SceneScriptState | None = None
    appearance: tuple[int, int, int] = (FIXTURE_MODEL, FIXTURE_LEVEL, FIXTURE_CAREER)
    visible_equipment: tuple[int, ...] = (0,) * 8
    equipment_flat_atbs: dict[int, int] = field(default_factory=dict)
    pending_item_use: tuple[float, PendingItemUse] | None = None
    item_motion: SocialAction | None = None
    item_feedback: dict[int, tuple[bytes, ...]] = field(default_factory=dict)
    pending_trial_cast: TrialCast | None = None
    trial_approach: TrialApproach | None = None
    manual_motion: GroundMotion | None = None
    fear_walk: FearWalk | None = None
    stopped_leg: tuple[float, GroundMotion, tuple[float, float, float]] | None = None
    trial_impacts: combat_rules.ImpactQueue = field(default_factory=combat_rules.ImpactQueue)
    sword_fields: list = field(default_factory=list)
    method_units: list[ActiveUnit | StageRelease | LineShot] = field(default_factory=list)
    banner: Banner | None = None
    orb: WaterOrb | None = None
    shield_remaining: int = 0
    longevity_at: float = 0
    statue_at: float = 0
    next_mana_pulse: float = 0
    ring_recovery: float = 0
    timed_buffs: dict = field(default_factory=dict)
    loss_timers: dict = field(default_factory=dict)
    healing_cycles: dict[int, HealingCycle] = field(default_factory=dict)
    buff_serial: int = 0
    visible_buffs: dict = field(default_factory=dict)
    ride: RideSeat | None = None
    trial_cooldowns: dict[int, float] = field(default_factory=dict)
    trial_repeat: tuple[int, int] | None = None
    loot_target: int | None = None
    idle_movement: tuple[int, ...] | None = None
    social_action: SocialAction | None = None
    pending_idle_movements: dict[int, tuple[int, ...] | None] = field(default_factory=dict)
    in_fight: bool = False
    fight_check_after: float = 0.0
    state_cursor: int = 0
    needs_training_baseline: bool = False
    visible_summons: dict[int, int] = field(default_factory=dict)
    dying_soldiers: dict[int, float] = field(default_factory=dict)
    visible_posture: dict[int, tuple] = field(default_factory=dict)
    missed_push: set[int] = field(default_factory=set)
    pending_fight_status: dict[int, bool] = field(default_factory=dict)
    sword_state: tuple[int, int] | None = None
    seal_group: int = 0
    seal_serial: int = 0
    seal_until: float = 0
    resonance_tick: float | None = None
    dodge_from: float = 0
    dodge_until: float = 0
    guard_since: float | None = None
    posture: HitPosture | None = None
    fury_tick: float | None = None
    rage_period: int | None = None
    recovery_second: int | None = None
    visible_seals: dict[int, tuple[int, int]] = field(default_factory=dict)
    self_group: int = 0
    self_serial: int = 0
    self_since: float = 0
    self_until: float = 0
    vigour_tick: float | None = None
    visible_self_states: dict[int, tuple[int, int]] = field(default_factory=dict)
    soldier: SummonedSoldier | None = None
    soldier_auto: dict[int, list[int]] = field(default_factory=dict)
    soldier_cooldowns: dict[tuple[int, int], float] = field(default_factory=dict)
    visible_npc_effects: dict[tuple[int, int, int], int] = field(default_factory=dict)
    pending_resists: deque[tuple[int, int | None, int]] = field(default_factory=deque)
    pending_npc_exits: dict[int, int] = field(default_factory=dict)
    pending_npc_hits: dict[int, tuple[int, tuple[bytes, ...]]] = field(default_factory=dict)
    pending_sword_states: dict[int, tuple[int, int] | None] = field(default_factory=dict)
    visible_sword_states: dict[int, tuple[int, int]] = field(default_factory=dict)
    preview_visible: dict[int, str] = field(default_factory=dict)
    last_trial_request: tuple[int, int] = (0, 0)
    recent_world_requests: deque[tuple[int, int, int | None, int, str | None]] = field(
        default_factory=lambda: deque(maxlen=32))
    world_request_sequence: int = 0
    moves_applied: int = 0
    move_method: int = 1
    pending_move_methods: dict[int, int] = field(default_factory=dict)
    talker_id: int | None = None
    chat_forwarded: int = 0
    noops_replied: int = 0
    closed: bool = False

    def npc_effect_duration(self, combat, npc, group, now, seconds):
        duration = npc.effect_duration(combat, group, now, seconds)
        if duration < seconds:
            self.pending_resists.append((npc.object_id, npc.generation, seconds - duration))
        return duration

    def grant_npc_effect(self, combat, npc, group, now, seconds):
        if resists_effect(combat, npc.effects, group, now):
            return False
        serial = npc.next_serial()
        if serial is None:
            return False
        duration = self.npc_effect_duration(combat, npc, group, now, seconds)
        npc.effects[group] = serial, now + duration
        return True


class NativeGatewayServer:
    """Real loopback UDP XCLS2 gateway integrating DH/QuickCrypt/Safe channels, GMS, World, and v11 saves."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        save_dir: Any = None,
        terrain_lookup: Callable[[int, float, float], float] | None = None,
        default_scene_id: int = 202,
        default_gzs_index: int = 1,
        world_scene: Any = None,
        use_1024bit_client_port: bool = False,
        client_lobby: bool = False,
        preview_world_entry: bool = False,
        preview_sight_radius: float | None = None,
        retransmit_interval: float = 0.15,
        position_worker=None,
        capture_world_actions: bool = False,
    ):
        if host != "127.0.0.1":
            raise ValueError("offline gateway must only bind loopback 127.0.0.1")
        self.host = host
        self.position_worker = position_worker
        self.capture_world_actions = capture_world_actions
        self.training_events = deque(maxlen=96)
        self.control_plane = OfflineControlPlane(save_dir=save_dir)
        self.terrain_lookup = terrain_lookup
        self.default_scene_id = default_scene_id
        self.default_gzs_index = default_gzs_index
        self.world_scene = world_scene
        self.client_lobby = client_lobby
        if preview_world_entry and world_scene is None:
            raise ValueError("world entry preview requires a constructed scene")
        if preview_sight_radius is not None and not (preview_world_entry and math.isfinite(preview_sight_radius)
                                                      and 0 < preview_sight_radius <= 4096):
            raise ValueError("sight preview requires world entry preview and a valid positive radius")
        self.preview_world_entry = preview_world_entry
        self.preview_sight_radius = preview_sight_radius
        self._trial_sight_pending = False
        self.retransmit_interval = retransmit_interval

        if use_1024bit_client_port and port % 4:
            raise ValueError("1024-bit DH client port must be divisible by four")
        for _ in range(64):
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                self._sock.bind((host, port))
            except OSError:
                self._sock.close()
                raise
            if not use_1024bit_client_port or self._sock.getsockname()[1] % 4 == 0:
                break
            self._sock.close()
        else:
            raise OSError("no loopback client port was assigned for 1024-bit DH")
        self._sock.setblocking(False)
        self._selector = selectors.DefaultSelector()
        self._selector.register(self._sock, selectors.EVENT_READ)

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._next_slot = 1
        self._next_tid = 1000
        self._next_client_id = 65536
        self._generation_counter = 1

        self.directory_by_client_id: dict[int, dict[str, Any]] = {}
        self.sessions_by_addr: dict[tuple[str, int], GatewayPeerSession] = {}
        self.online_by_char_name: dict[str, GatewayPeerSession] = {}
        self.handshake_rejections: dict[str, int] = {}
        self.preproof_frame_kinds: dict[int, int] = {}
        self.login_outcomes: dict[str, int] = {}
        self.lobby_counts: dict[str, int] = {}
        self.ack_rejections: dict[str, int] = {}
        self.last_login_format_error: str | None = None
        self.last_fixture_credential_check: dict[str, bool | int] | None = None
        self.last_rejected_hello: dict[str, Any] | None = None
        self.stats = {
            "datagrams_in": 0,
            "datagrams_out": 0,
            "handshakes_ok": 0,
            "handshakes_rejected": 0,
            "retransmits": 0,
            "closes": 0,
            "rust_position_rejections": 0,
            "rust_fight_rejections": 0,
            "sentry_projectile_failures": 0,
            "sentry_field_failures": 0,
        }

    @property
    def address(self) -> tuple[str, int]:
        return self._sock.getsockname()

    @property
    def port(self) -> int:
        return int(self.address[1])

    def start(self) -> "NativeGatewayServer":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="native-gateway-udp", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        try:
            self._selector.unregister(self._sock)
        except Exception:
            pass
        self._selector.close()
        self._sock.close()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once(timeout=0.02)

    def provision_route(
        self,
        *,
        account: str,
        account_id: int,
        character_id: int,
        character_name: str,
        password: str = "pw",
        client_id: int | None = None,
        route_password: int | None = None,
        scene_id: int | None = None,
        gzs_index: int | None = None,
        default_xyz: list[float] | tuple[float, float, float] | None = None,
    ) -> dict[str, Any]:
        """Allocate CAAFS + GMS_WANT_CLS ticket for a managed bot account."""
        with self._lock:
            cid = client_id if client_id is not None else self._next_client_id
            if client_id is None:
                self._next_client_id += 1
            else:
                self._next_client_id = max(self._next_client_id, cid + 1)
            pwd = (cid ^ 0x4A5B6C7D) & 0xFFFFFFFF if route_password is None else (int(route_password) & 0xFFFFFFFF)
            eff_gzs = self.default_gzs_index if gzs_index is None else gzs_index
            eff_scene = self.default_scene_id if scene_id is None else scene_id

            caafs = self.control_plane.allocate_caafs(ip=0x7F000001, route_password=pwd)
            want = self.control_plane.gms_want_cls(cid, pwd, gzs_index=eff_gzs)
            self.directory_by_client_id[cid] = {
                "client_id": cid,
                "route_password": pwd,
                "account": account,
                "password": password,
                "account_id": int(account_id),
                "character_id": int(character_id),
                "character_name": character_name,
                "scene_id": eff_scene,
                "gzs_index": eff_gzs,
                "default_xyz": list(default_xyz) if default_xyz is not None else list(self.control_plane.safe_default_xyz),
                "fallback_xyz": tuple(default_xyz) if default_xyz is not None else None,
            }
            return {
                "client_id": cid,
                "route_password": pwd,
                "account": account,
                "account_id": int(account_id),
                "character_id": int(character_id),
                "character_name": character_name,
                "scene_id": eff_scene,
                "gzs_index": eff_gzs,
                "caafs_alloc": caafs,
                "gms_want_cls": want,
            }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            report = {
                "address": f"{self.address[0]}:{self.address[1]}",
                "stats": dict(self.stats),
                **({"training_events": list(self.training_events)} if self.training_events else {}),
                "handshake_rejections": dict(self.handshake_rejections),
                "preproof_frame_kinds": dict(self.preproof_frame_kinds),
                "login_outcomes": dict(self.login_outcomes),
                "lobby_counts": dict(self.lobby_counts),
                "ack_rejections": dict(self.ack_rejections),
                "last_login_format_error": self.last_login_format_error,
                "last_fixture_credential_check": self.last_fixture_credential_check,
                "last_rejected_hello": self.last_rejected_hello,
                "active_sessions": len(self.sessions_by_addr),
                "sessions": [
                    {"character_id": session.character_id, "handshake_complete": session.handshake_complete,
                     "logged_in": session.logged_in, "selected_character_id": session.selected_character_id,
                     "selected_line_index": session.selected_line_index,
                     "line_selection_request": session.line_selection_request,
                     "start_confirmation_pending": session.pending_start_tid is not None,
                     "pending_reliable_packets": {channel: len(sender.pending)
                                                  for channel, sender in session.senders.items()},
                     "in_world": session.in_world, "moves_applied": session.moves_applied,
                     **({"rust_position": {"generation": session.rust_position.generation,
                                            "revision": session.rust_position.revision,
                                            "xyz": session.rust_position.xyz}}
                        if session.rust_position is not None else {}),
                     **({"idle_movement": session.idle_movement} if self.capture_world_actions else {}),
                     **({"in_fight": session.in_fight} if self.capture_world_actions else {}),
                     **({"sword_stacks": session.sword_state[0] - 63 if session.sword_state else 0}
                        if self.capture_world_actions else {}),
                     "recent_world_requests": [
                         {"opcode": opcode, "variant": variant, "length": length,
                          **({"sequence": sequence} if self.capture_world_actions else {}),
                          **({"body_hex": body_hex} if body_hex is not None else {})}
                         for sequence, opcode, variant, length, body_hex in session.recent_world_requests
                     ],
                     "equipment_flat_atbs": session.equipment_flat_atbs.copy(),
                     **({"scene_script": {"callbacks": session.scene_script.callbacks,
                                          "pending_timers": len(session.scene_script.timers),
                                          "error": session.scene_script.error}}
                        if session.scene_script is not None else {})}
                    for session in self.sessions_by_addr.values()
                ],
                "online_characters": sorted(self.online_by_char_name),
                "cls_routes": len(self.control_plane.cls_routes),
                **({"world": self.world_scene.snapshot()} if self.world_scene is not None else {}),
            }
            if self.preview_sight_radius is not None:
                report["preview_sight"] = {session.character_id: dict(session.preview_visible)
                                           for session in self.online_by_char_name.values()}
            return report

    def _send_raw(self, addr: tuple[str, int], raw: bytes) -> None:
        self._sock.sendto(raw, addr)
        self.stats["datagrams_out"] += 1

    def _queue_encrypted(self, session: GatewayPeerSession, channel: int, payload: bytes, *, packed: bool = False) -> None:
        sender = session.senders[channel]
        cipher = session.tx_ciphers[channel]
        seq_start = sender.next_sequence
        frames = sender.queue(payload, lambda p: cipher.transform(p, decrypt=False), packed=packed)
        now = time.monotonic()
        for idx, raw in enumerate(frames):
            seq = (seq_start + idx) & 0xFFFF
            session.pending_tx_times[(channel, seq)] = now
            self._send_raw(session.addr, raw)

    def _queue_world_preview(self, session: GatewayPeerSession, payload: bytes) -> None:
        # Native sized world unicasts use GZS internal D5, which CLS wraps with 70.
        if session.original_client:
            payload = b"\x70" + payload[1:]
        self._queue_encrypted(session, 0, payload)

    def _flush_retransmits(self) -> None:
        now = time.monotonic()
        for session in list(self.sessions_by_addr.values()):
            if not session.handshake_complete or session.closed:
                continue
            for ch, sender in session.senders.items():
                for seq, raw in sender.unacked_datagrams():
                    last_sent = session.pending_tx_times.get((ch, seq), 0.0)
                    if now - last_sent >= self.retransmit_interval:
                        session.pending_tx_times[(ch, seq)] = now
                        self._send_raw(session.addr, raw)
                        self.stats["retransmits"] += 1

    def poll_once(self, timeout: float = 0.02) -> int:
        events = self._selector.select(timeout=timeout)
        handled = 0
        with self._lock:
            for _key, _mask in events:
                while True:
                    try:
                        raw, addr = self._sock.recvfrom(4096)
                    except BlockingIOError:
                        break
                    except OSError:
                        break
                    self.stats["datagrams_in"] += 1
                    self._handle_datagram(raw, addr)
                    handled += 1
            self._flush_retransmits()
            self._poll_scene_scripts()
            self._poll_item_uses()
            self._poll_resource_recovery()
            self._poll_trial_casts()
            self._poll_fight_status()
            self._poll_sword_states()
            self._poll_idle_movements()
            now = time.monotonic()
            for session in self.online_by_char_name.values():
                if session.social_action is not None and now >= session.social_action.ends_at:
                    session.social_action = None
        return handled

    def _poll_scene_scripts(self):
        script = self.world_scene.entry_script if self.world_scene is not None else None
        if script is None:
            return
        now = time.monotonic_ns() // 1_000_000
        for session in self.online_by_char_name.values():
            state = session.scene_script
            if state is None:
                continue
            script.poll(now, state, session.character_id, session.position_xyz)
            if state.direct_quest_requested and not script.near_teacher(session.position_xyz):
                state.direct_quest_requested = False
            action = None
            if state.trial_quest_requested:
                state.trial_quest_requested = False
                action = script.accept_trial_quest
            elif state.trial_completion_requested:
                state.trial_completion_requested = False
                action = script.complete_trial_quest
            elif state.direct_quest_requested and state.flags.get(TUTORIAL_STEP) == 2:
                state.direct_quest_requested = False
                action = script.complete_welcome_quest
            if action is not None:
                try:
                    result = action(
                        now, state, session.character_id, session.position_xyz, session.saved_entry_blob,
                    )
                    if result is not None:
                        updated_state, updated_blob = result
                        updated_blob = relocate_player_save(updated_blob, scene_id=session.scene_id,
                                                            gzs_index=session.gzs_index,
                                                            position_xyz=session.position_xyz)
                        self.control_plane.write_v11_save(str(session.character_id), updated_blob)
                        session.saved_entry_blob = updated_blob
                        session.scene_script = state = updated_state
                except (OSError, ValueError) as exc:
                    state.error = f"{action.__name__}: {exc}"
            sender = session.senders[0]
            while state.packets and nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(session, state.packets.popleft())

    def _handle_datagram(self, raw: bytes, addr: tuple[str, int]) -> None:
        try:
            kind, slot, channel = nt.open_frame(raw)
        except nt.WireError:
            return

        if kind == nt.FRAME_HELLO:
            self._handle_hello(raw, addr)
            return

        session = self.sessions_by_addr.get(addr)
        if session is None or session.closed:
            self._send_raw(addr, nt.encode_close(0, 3))
            return

        if kind == nt.FRAME_PROOF:
            self._handle_proof(raw, session)
            return

        if kind == nt.FRAME_CLOSE:
            self._close_session(session, notify_peer=False)
            return

        if not session.handshake_complete:
            self.preproof_frame_kinds[kind] = self.preproof_frame_kinds.get(kind, 0) + 1
            if session.original_client:
                if kind == nt.FRAME_DATA and slot == session.server_slot and channel == 0:
                    self._handle_login_first_data(raw, session)
                return
            if kind == nt.FRAME_DATA and slot == session.server_slot and channel in (0, 1):
                return
            self._send_raw(addr, nt.encode_close(0, 4))
            return

        if kind == nt.FRAME_NOOP:
            try:
                noop = nt.decode_noop(raw, local_slot=session.server_slot)
            except nt.WireError:
                return
            reply = nt.build_noop_reply(noop, peer_slot=0, now_ms=(time.monotonic_ns() // 1_000_000) & 0xFFFFFFFF)
            if reply is not None:
                session.noops_replied += 1
                self._send_raw(session.addr, reply)
            return

        if kind == nt.FRAME_ACK5:
            try:
                ack_slot, records = nt.decode_ack5(raw)
            except nt.WireError:
                self.ack_rejections["format"] = self.ack_rejections.get("format", 0) + 1
                return
            if ack_slot != session.server_slot:
                self.ack_rejections["slot"] = self.ack_rejections.get("slot", 0) + 1
                return
            for ch, ack in records.items():
                session.senders[ch].apply_ack(ack)
                for key in [k for k in session.pending_tx_times if k[0] == ch and k[1] not in session.senders[ch].pending]:
                    session.pending_tx_times.pop(key, None)
            return

        if kind == nt.FRAME_DATA:
            if slot != session.server_slot or channel not in (0, 1):
                return
            receiver = session.receivers[channel]
            rx_cipher = session.rx_ciphers[channel]
            try:
                messages = receiver.feed(raw, lambda c: rx_cipher.transform(c, decrypt=True))
            except nt.WireError:
                self._close_session(session, reason=2, notify_peer=True)
                return
            if receiver.ack_needed:
                self._send_raw(session.addr, nt.encode_ack5(0, {channel: receiver.build_ack()}))
                receiver.ack_needed = False
            for msg in messages:
                self._dispatch_message(session, channel, msg)

    def _handle_login_first_data(self, raw: bytes, session: GatewayPeerSession) -> None:
        if not session.receivers:
            self._initialize_safe_channels(session)
        receiver = session.receivers[0]
        cipher = session.rx_ciphers[0]
        try:
            messages = receiver.feed(raw, lambda data: cipher.transform(data, decrypt=True))
            if not messages:
                return
            _, route, body = nt.unwrap_client_route(messages[0])
            if route != nt.ROUTE_GMS or not body.startswith(b"\x03"):
                raise nt.WireError("first client message must be GMS LOGIN")
        except nt.WireError:
            self._note_handshake_rejection("first_login_frame")
            self._close_session(session, reason=2, notify_peer=True)
            return

        self._finish_transport_handshake(session)
        self._send_raw(session.addr, nt.encode_ack5(0, {0: receiver.build_ack()}))
        receiver.ack_needed = False
        for message in messages:
            self._dispatch_message(session, 0, message)

    def _handle_hello(self, raw: bytes, addr: tuple[str, int]) -> None:
        try:
            hello = nt.decode_hello(raw)
        except nt.WireError as exc:
            self._note_handshake_rejection("hello")
            self.last_rejected_hello = {"bytes": len(raw), "header_hex": raw[1:7].hex(), "detail": str(exc)}
            self._send_raw(addr, nt.encode_reject(0, 2))
            return

        cid = hello["client_id"]
        pending = self.sessions_by_addr.get(addr)
        if pending is not None and not pending.handshake_complete and pending.pending_hello == raw:
            self._send_raw(addr, pending.pending_challenge)
            return
        ext_bytes = struct.pack("<II", cid, hello["route_password"])
        accept = self.control_plane.cls_accept_slot(ext_bytes)
        if not accept.get("accepted"):
            self._note_handshake_rejection(accept["reason"])
            self._send_raw(addr, nt.encode_close(0, int(accept["close_reason"])))
            return

        account_entry = self.directory_by_client_id.get(cid)
        if account_entry is None:
            self._note_handshake_rejection("route_directory")
            self._send_raw(addr, nt.encode_close(0, 3))
            return

        s_priv, s_pub = nt.generate_dh_keypair()
        try:
            shared_key = nt.derive_shared_key(s_priv, hello["client_pub128"])
        except nt.WireError:
            self._note_handshake_rejection("dh_key")
            self._send_raw(addr, nt.encode_close(0, 2))
            return

        server_slot = self._next_slot
        self._next_slot = 1 if self._next_slot >= 8190 else self._next_slot + 1
        challenge = nt.encode_challenge(
            s_pub, server_slot=server_slot, noop_interval_ms=30000,
            drop_timeout_ms=100000, address_window_ms=100000)

        session = GatewayPeerSession(
            addr=addr,
            server_slot=server_slot,
            client_id=cid,
            account=account_entry["account"],
            account_id=account_entry["account_id"],
            character_id=account_entry["character_id"],
            character_name=account_entry["character_name"],
            shared_key=shared_key,
            scene_id=account_entry["scene_id"],
            gzs_index=account_entry["gzs_index"],
            pending_hello=raw,
            pending_challenge=challenge,
            original_client=self.client_lobby and raw[1] == 0x81,
            position_xyz=list(account_entry["default_xyz"]),
            fallback_xyz=account_entry["fallback_xyz"],
        )
        self.sessions_by_addr[addr] = session
        self._send_raw(addr, challenge)

    def _handle_proof(self, raw: bytes, session: GatewayPeerSession) -> None:
        try:
            info = nt.verify_proof(raw, session.shared_key)
        except nt.WireError:
            self._note_handshake_rejection("proof")
            self._send_raw(session.addr, nt.encode_close(0, 2))
            self.sessions_by_addr.pop(session.addr, None)
            return

        if not session.handshake_complete:
            if not session.receivers:
                self._initialize_safe_channels(session)
            self._finish_transport_handshake(session)
        self._send_raw(session.addr, nt.encode_proof_ack(info["counter"], peer_slot=0))

    def _initialize_safe_channels(self, session: GatewayPeerSession) -> None:
        session.tx_ciphers = {ch: nt.NativeQuickCrypt(session.shared_key) for ch in (0, 1)}
        session.rx_ciphers = {ch: nt.NativeQuickCrypt(session.shared_key) for ch in (0, 1)}
        session.receivers = {ch: nt.SafeReceiver(ch, local_slot=session.server_slot) for ch in (0, 1)}
        session.senders = {ch: nt.SafeSender(0, channel=ch) for ch in (0, 1)}

    def _finish_transport_handshake(self, session: GatewayPeerSession) -> None:
        session.handshake_complete = True
        session.pending_hello = b""
        session.pending_challenge = b""
        self.stats["handshakes_ok"] += 1

    def _note_handshake_rejection(self, reason: str) -> None:
        self.stats["handshakes_rejected"] += 1
        self.handshake_rejections[reason] = self.handshake_rejections.get(reason, 0) + 1

    def _close_session(self, session: GatewayPeerSession, *, reason: int = 0, notify_peer: bool = False) -> None:
        if session.closed:
            return
        if session.in_world and session.selected_character_id is not None:
            self._persist_session_leave(session, opcode=LOGOUT_OPCODE)
        session.closed = True
        if self.online_by_char_name.get(session.character_name) is session:
            self.online_by_char_name.pop(session.character_name)
        self.sessions_by_addr.pop(session.addr, None)
        self.stats["closes"] += 1
        if notify_peer:
            self._send_raw(session.addr, nt.encode_close(0, reason))

    def restart_training(self, blob, objects, targets, *, boss_run=None):
        """Retire the old owner before replacing the single training slot."""
        with self._lock:
            world = self.world_scene
            isolated = (any(n.training_dummy for n in targets.values()) if boss_run is None else
                        boss_run.actor in targets and objects[boss_run.actor].get("practice_boss") == boss_run.stage)
            if (not world.practice_sentries or not isolated
                    or any(s.character_id != 90001 for s in self.sessions_by_addr.values())):
                raise ValueError("expected an isolated training session")
            for session in tuple(self.sessions_by_addr.values()):
                self._close_session(session, notify_peer=True)
            if world.members or self.online_by_char_name:
                raise ValueError("previous training character has not left")
            # A v11 replacement alone cannot override the Rust checkpoint
            # left behind after a melee approach or revival.
            from field_combat import PRACTICE_SPAWN
            spawn = world.resolve_entry(PRACTICE_SPAWN)["xyz"]
            worker = self.position_worker
            previous = worker.candidate(90001, 7001, spawn)
            current = worker.enter(90001, 7001, previous)
            try:
                moved = worker.move(90001, current, spawn)
                try:
                    self.control_plane.write_v11_save("90001", blob)
                except (ValueError, OSError):
                    worker.move(90001, moved, previous.xyz)
                    raise
            finally:
                worker.leave(90001, current)
            world.refresh_objects = objects
            world.boss_run = boss_run
            world.orb_ready_at = 0
            world.next_player_auto_id = max(objects) + 1
            world.pending_respawns.clear()
            world.trial_combat.crystals = targets
            world.trial_combat.sentry_fights.clear()
            world.trial_combat.released_units.clear()
            self._trial_sight_pending = False

    def _persist_session_leave(self, session: GatewayPeerSession, *, opcode: int) -> None:
        if session.revive_at is not None:
            self._return_from_death(session, leaving=True)
        gen = self._generation_counter
        self._generation_counter += 1
        payload = nt.wrap_client_route(
            nt.ROUTE_GMS,
            bytes([opcode]) + __import__("json").dumps(
                {
                    "scene_id": session.scene_id,
                    "gzs_index": session.gzs_index,
                    "position_xyz": session.position_xyz,
                }
            ).encode("utf-8"),
        )
        save = session.saved_entry_blob
        if session.scene_script is not None:
            save = update_player_dword_flags(save, session.scene_script.flags)
        if self.position_worker is None:
            self.control_plane.route_and_dispatch(session.client_id, payload, owner_generation=gen, preserved_save=save)
            self._clear_world_session(session)
            return
        if session.rust_position is None:
            self._clear_world_session(session)
            return
        try:
            self.position_worker.leave(session.character_id, session.rust_position)
            self.control_plane.route_and_dispatch(session.client_id, payload, owner_generation=gen, preserved_save=save)
        except PositionWorkerError:
            # A stale owner cannot project its location back into v11.
            self.stats["rust_position_rejections"] += 1
        finally:
            self._clear_world_session(session)

    def _clear_world_session(self, session):
        self._remove_orb(session)
        self._remove_banner(session)
        for actor in session.dying_soldiers:
            self.world_scene.refresh_objects.pop(actor, None)
            self._trial_sight_pending = True
        session.dying_soldiers.clear()
        if session.soldier is not None:
            self.world_scene.refresh_objects.pop(session.soldier.actor, None)
            session.soldier = None
            self._trial_sight_pending = True
        session.visible_npc_effects.clear()
        session.pending_npc_hits.clear()
        session.pending_npc_exits.clear()
        session.pending_resists.clear()
        if self.world_scene is not None:
            self.world_scene.leave(session)
        session.in_world = False
        session.saved_entry_blob = None
        session.revive_at = None
        session.revival_offer = None
        session.rust_position = None
        session.pending_item_use = None
        session.item_motion = None
        session.item_feedback.clear()
        session.pending_trial_cast = None
        session.trial_impacts.clear()
        session.sword_fields.clear()
        session.method_units.clear()
        session.timed_buffs.clear()
        session.loss_timers.clear()
        session.shield_remaining = session.next_mana_pulse = 0
        session.healing_cycles.clear()
        session.visible_buffs.clear()
        session.trial_cooldowns.clear()
        session.ride = None
        session.soldier_auto.clear()
        session.soldier_cooldowns.clear()
        session.trial_repeat = None
        session.trial_approach = None
        session.manual_motion = None
        session.moving = False
        session.loot_target = None
        session.idle_movement = None
        session.in_fight = False
        session.fight_check_after = 0
        session.state_cursor = 0
        session.needs_training_baseline = False
        session.visible_summons.clear()
        session.visible_posture.clear()
        session.missed_push.clear()
        session.pending_fight_status.clear()
        session.sword_state = None
        session.seal_group = session.seal_serial = 0
        session.seal_until = 0
        session.resonance_tick = None
        session.dodge_from = session.dodge_until = 0
        session.guard_since = None
        session.posture = None
        session.fury_tick = session.rage_period = None
        session.recovery_second = None
        session.visible_seals.clear()
        session.self_group = session.self_serial = 0
        session.self_since = session.self_until = 0
        session.vigour_tick = None
        session.visible_self_states.clear()
        session.pending_sword_states.clear()
        session.visible_sword_states.clear()
        session.social_action = None
        session.yaw = 0
        session.action_seed = 0
        session.pending_idle_movements.clear()
        session.scene_script = None
        session.talker_id = None
        session.move_method = 1
        session.pending_move_methods.clear()
        if self.online_by_char_name.get(session.character_name) is session:
            self.online_by_char_name.pop(session.character_name)
        session.preview_visible.clear()
        self._refresh_preview_sight()

    def _refresh_preview_sight(self) -> None:
        if self.preview_sight_radius is None:
            return
        self._trial_sight_pending = refresh_sight(
            self.world_scene, self.online_by_char_name.values(), self.preview_sight_radius,
            self._queue_world_preview, self._posture_packet)

    def _dispatch_message(self, session: GatewayPeerSession, channel: int, msg: bytes) -> None:
        if channel == 1:
            self._dispatch_chat_channel(session, msg)
            return
        try:
            _prefix, route_idx, body = nt.unwrap_client_route(msg)
        except nt.WireError:
            self._close_session(session, reason=2, notify_peer=True)
            return
        if route_idx == nt.ROUTE_GMS:
            self._dispatch_gms(session, body)
        elif route_idx == nt.ROUTE_CURRENT_GZS or route_idx == session.gzs_index:
            self._dispatch_world(session, body)

    def _note_login_outcome(self, outcome: str) -> None:
        self.login_outcomes[outcome] = self.login_outcomes.get(outcome, 0) + 1

    def _dispatch_gms(self, session: GatewayPeerSession, body: bytes) -> None:
        import json

        if body.startswith(b"\x03"):
            try:
                req = nt.decode_gms_login_req(body)
            except (nt.WireError, UnicodeError) as error:
                self.last_login_format_error = str(error) if isinstance(error, nt.WireError) else "invalid account encoding"
                self._note_login_outcome("request_format")
                self._queue_encrypted(session, 0, nt.encode_gms_login_reply(2, session.client_id, 0))
                return
            entry = self.directory_by_client_id[session.client_id]
            account_matches = req["account"] == entry["account"]
            received = req["password"].encode("ascii", "surrogateescape")
            expected = entry["password"].encode("utf-8")
            plain_matches = hmac.compare_digest(received, expected)
            md5_hex_matches = False
            if session.original_client:
                digest = hashlib.md5(expected, usedforsecurity=False).hexdigest().encode("ascii")
                md5_hex_matches = hmac.compare_digest(received.lower(), digest)
            if self.client_lobby and entry["account"] == "gwbot1":
                self.last_fixture_credential_check = {
                    "account_matches": account_matches,
                    "password_bytes": len(received),
                    "plain_matches": plain_matches,
                    "md5_hex_matches": md5_hex_matches,
                }
            password_matches = md5_hex_matches if session.original_client else plain_matches
            if not account_matches or not password_matches:
                self._note_login_outcome("credentials")
                self._queue_encrypted(session, 0, nt.encode_gms_login_reply(2, session.client_id, 0))
                return
            gen = self._generation_counter
            self._generation_counter += 1
            cp_pkt = nt.wrap_client_route(
                nt.ROUTE_GMS,
                bytes([LOGIN_OPCODE]) + json.dumps({"account_id": session.account_id}).encode("utf-8"),
            )
            self.control_plane.route_and_dispatch(session.client_id, cp_pkt, owner_generation=gen)
            session.logged_in = True
            self._note_login_outcome("accepted")
            self._queue_encrypted(session, 0, nt.encode_gms_login_reply(1, session.client_id, session.account_id))
            return

        if not session.logged_in:
            self._close_session(session, reason=4, notify_peer=True)
            return

        if body == b"\x04\x01":
            self._note_lobby("character_list_requested")
            if session.original_client:
                has_character = self._send_character_preview(session)
                character_id = session.character_id if has_character else 0
                self._queue_encrypted(session, 0, nt.encode_gms_charinfo_reply(0, character_id))
            else:
                self._queue_encrypted(session, 0, nt.encode_gms_charinfo_reply(0, session.character_id))
                if self.client_lobby:
                    self._send_character_preview(session)
            return

        if body.startswith(b"\x04\x03") and session.original_client:
            self._create_lobby_character(session, body)
            return

        if body == b"\x07" and self.client_lobby:
            self._note_lobby("line_list_requested")
            self._queue_encrypted(session, 0, CAPTURED_LINE_LIST)
            return

        if body.startswith(b"\x04\x04"):
            self._note_lobby("character_selection_requested")
            try:
                req = nt.decode_gms_select_char_req(body)
            except (nt.WireError, UnicodeError):
                self._queue_encrypted(session, 0, nt.encode_gms_select_char_reply(1, 0))
                return
            if req["character_id"] != session.character_id:
                self._queue_encrypted(session, 0, nt.encode_gms_select_char_reply(
                    1 if self.client_lobby else 2, req["character_id"]))
                return
            gen = self._generation_counter
            self._generation_counter += 1
            cp_pkt = nt.wrap_client_route(
                nt.ROUTE_GMS,
                bytes([SELECT_CHAR_OPCODE]) + json.dumps({"only_id": session.character_id}).encode("utf-8"),
            )
            self.control_plane.route_and_dispatch(session.client_id, cp_pkt, owner_generation=gen)
            session.selected_character_id = session.character_id
            session.selected_line_index = None
            self._queue_encrypted(session, 0, nt.encode_gms_select_char_reply(
                0 if self.client_lobby else 1, session.character_id))
            return

        if body.startswith(b"\x08") and session.original_client:
            self._note_lobby("line_selection_requested")
            requested_line = body[1] if len(body) >= 2 else None
            session.line_selection_request = (len(body), requested_line)
            if requested_line == session.gzs_index and session.selected_character_id is not None:
                session.selected_line_index = requested_line
                self._queue_encrypted(session, 0, b"\x70\x08\x01")
            else:
                self._queue_encrypted(session, 0, b"\x70\x08\x00")
            return

        if body == b"\x18":
            self._note_lobby("start_check_requested")
            if session.selected_character_id is None and not session.original_client:
                self._queue_encrypted(session, 0, nt.encode_gms_start_result(2, queue_size=0))
                return
            tid = self._next_tid
            self._next_tid += 1
            session.pending_start_tid = tid
            self._queue_encrypted(session, 0, nt.encode_gms_start_verify(tid))
            return

        if body.startswith(b"\x05"):
            self._note_lobby("start_confirmation_requested")
            try:
                tid = nt.decode_gms_confirm_start_req(body)
            except nt.WireError:
                self._queue_encrypted(session, 0, nt.encode_gms_start_result(2, queue_size=0))
                return
            if (session.pending_start_tid != tid or session.selected_character_id is None
                    or (session.original_client and session.selected_line_index != session.gzs_index)):
                self._queue_encrypted(session, 0, nt.encode_gms_start_result(2, queue_size=0))
                return
            session.pending_start_tid = None
            gen = self._generation_counter
            self._generation_counter += 1
            spawn_xyz = list(session.position_xyz)
            rust_candidate = rust_position = None
            blob = load_packet = None
            scene_script = None
            initial_attributes = []
            starter_packets = []
            checkpoint_entry = False
            appearance = (FIXTURE_MODEL, FIXTURE_LEVEL, FIXTURE_CAREER)
            visible_equipment = (0,) * 8
            equipment_flat_atbs = {}
            if self.world_scene is not None:
                try:
                    blob = self.control_plane.read_v11_save(str(session.character_id))
                    entry = None
                    if blob is not None:
                        entry = self.world_scene.prepare_saved_entry(session, blob, session.fallback_xyz)
                        spawn_xyz = entry["placement"]["xyz"]
                    else:
                        spawn_xyz = self.world_scene.enter_position(session, spawn_xyz)
                    if self.position_worker is not None:
                        rust_candidate = self.position_worker.candidate(
                            session.character_id, session.account_id, spawn_xyz)
                        spawn_xyz = list(rust_candidate.xyz)
                    if self.preview_world_entry:
                        if blob is not None:
                            atbs = decode_player_save(blob)["safe_atbs"]
                            appearance = (atbs.get("0", FIXTURE_MODEL) & 0xFFFF,
                                          atbs.get("1", FIXTURE_LEVEL) & 0xFF, atbs.get("42", FIXTURE_CAREER) & 0xFF)
                            load_data = relocate_player_save(blob, scene_id=session.scene_id,
                                                            gzs_index=session.gzs_index, position_xyz=spawn_xyz)
                        else:
                            blob = load_data = fixture_player_data(session, position_xyz=spawn_xyz)
                        if session.original_client:
                            if self.world_scene.starter_tables is not None:
                                initialized = initialize_starter_inventory(self.world_scene.starter_tables,
                                                                          load_data, int(time.time()))
                                if initialized is not None:
                                    blob, starter_packets = initialized
                                    checkpoint_entry = True
                                else:
                                    migrated, starter_packets = initialize_shortcuts(self.world_scene.starter_tables,
                                                                                     load_data)
                                    if starter_packets:
                                        blob = load_data = migrated
                                        checkpoint_entry = True
                            attributes = read_player_attributes(blob)
                            if checkpoint_entry:
                                appearance = (appearance[0], attributes[1], appearance[2])
                            if self.world_scene.starter_tables is not None:
                                visible_equipment = player_equipment_appearance(
                                    self.world_scene.starter_tables, blob, appearance[0],
                                )
                                equipment_flat_atbs = flat_equipment_attributes(self.world_scene.starter_tables, blob)
                            initial_attributes = [encode_player_attribute(index, attributes[index])
                                                  for index in sorted(attributes.keys() & self.world_scene.client_attribute_ids)]
                            load_data = player_save_for_client(load_data, snapshot_items=True)
                            if self.world_scene.entry_script is not None:
                                scene_script = self.world_scene.entry_script.enter(
                                    time.monotonic_ns() // 1_000_000, session.character_id, blob,
                                )
                        # A successful native STARTGAME carries PLAYERGO mode 1 through GSDB.
                        load_mode = 1 if session.original_client else 0
                        load_packet = encode_load_data(load_data, mode=load_mode, flag=0, value=0,
                                                       frame_bounded=session.original_client)
                        self._check_entry_send_window(session, spawn_xyz, load_packet,
                                                      len(initial_attributes) + len(starter_packets))
                        nav_id = (int(entry["placement"]["navigation_id"], 16)
                                  if entry is not None and rust_candidate is None
                                  else self.world_scene.preview_navigation_id(spawn_xyz))
                        model, level, career = appearance
                        own_create = encode_player_create(
                            object_auto_id=self.world_scene.next_player_auto_id, model=model,
                            level=level, career=career, xyz=spawn_xyz, nav_id=nav_id,
                            only_id=session.character_id, name=session.character_name, equipment=visible_equipment)
                except (LookupError, OSError, ValueError) as error:
                    if isinstance(error, PositionWorkerError):
                        self.stats["rust_position_rejections"] += 1
                    self._queue_encrypted(session, 0, nt.encode_gms_start_result(2, queue_size=0))
                    return
            elif self.terrain_lookup is not None:
                try:
                    spawn_xyz[1] = float(self.terrain_lookup(session.scene_id, spawn_xyz[0], spawn_xyz[2]))
                except Exception:
                    pass
            cp_pkt = nt.wrap_client_route(
                nt.ROUTE_GMS,
                bytes([ENTER_LINE_OPCODE])
                + json.dumps(
                    {
                        "gzs_index": session.gzs_index,
                        "scene_id": session.scene_id,
                        "position_xyz": spawn_xyz,
                    }
                ).encode("utf-8"),
            )
            try:
                if rust_candidate is not None:
                    rust_position = self.position_worker.enter(
                        session.character_id, session.account_id, rust_candidate)
                    previous = self.online_by_char_name.get(session.character_name)
                    if (previous is not None and previous is not session
                            and previous.character_id == session.character_id):
                        # The Rust generation has advanced. Drop the previous session's
                        # in-memory commands without a legacy location write.
                        self._clear_world_session(previous)
                res = self.control_plane.route_and_dispatch(
                    session.client_id, cp_pkt, owner_generation=gen,
                    resolved_entry_xyz=spawn_xyz if self.world_scene is not None else None, preserved_save=blob,
                    checkpoint_entry=checkpoint_entry)
            except (ControlPlaneProtocolError, OSError, PositionWorkerError) as error:
                if isinstance(error, PositionWorkerError):
                    self.stats["rust_position_rejections"] += 1
                if rust_position is not None:
                    try:
                        self.position_worker.leave(session.character_id, rust_position)
                    except PositionWorkerError:
                        self.stats["rust_position_rejections"] += 1
                self._queue_encrypted(session, 0, nt.encode_gms_start_result(2, queue_size=0))
                return
            session.position_xyz = list(res["spawn_xyz"])
            session.rust_position = rust_position
            session.saved_entry_blob = blob
            session.scene_script = scene_script
            if (self._field_combat_enabled(session) and rust_position is not None and blob
                    and decode_player_save(blob)["safe_fields"].get("dead_area_id")):
                session.revive_at = time.monotonic() + self._field_return_delay()
            session.appearance = appearance
            session.visible_equipment = visible_equipment
            session.equipment_flat_atbs = equipment_flat_atbs
            if self.world_scene is not None:
                self.world_scene.update_member(session, session.position_xyz)
            session.in_world = True
            self.online_by_char_name[session.character_name] = session
            start_result = nt.encode_gms_start_result(1, queue_size=None if session.original_client else 0)
            # Native GMS sends success after the world returns PLAYERGO_RST.
            result_after_world_entry = session.original_client and self.preview_world_entry
            if not result_after_world_entry:
                self._queue_encrypted(session, 0, start_result)
            if self.preview_world_entry:
                object_auto_id = self.world_scene.player_auto_ids[session.character_id]
                self._queue_world_preview(session, load_packet)
                for packet in initial_attributes:
                    self._queue_world_preview(session, packet)
                for packet in starter_packets:
                    self._queue_world_preview(session, packet)
                self._queue_world_preview(session, encode_scene_init(
                    scene_id=session.scene_id, scene_auto_id=self.world_scene.construction["instance_id"],
                    object_auto_id=object_auto_id,
                    x=session.position_xyz[0], z=session.position_xyz[2], game_time=0))
                self._queue_world_preview(session, own_create)
                self._queue_world_preview(session, encode_character_create_followup(object_auto_id))
                if session.original_client and getattr(self.world_scene, "practice_sentries", False):
                    session.needs_training_baseline = True
                if result_after_world_entry:
                    self._queue_encrypted(session, 0, start_result)
                self._refresh_preview_sight()

    def _check_entry_send_window(self, session, spawn_xyz, load_packet, additional_messages):
        sender = session.senders[0]
        present = nt.seq_distance(sender.next_sequence, sender.base)
        fragments = (len(load_packet) + nt.MAX_FRAGMENT_PAYLOAD - 1) // nt.MAX_FRAGMENT_PAYLOAD
        initial_frames = 4 + additional_messages  # STARTGAME result, scene init, own creation and post-create flag.
        if self.preview_sight_radius is not None:
            _, players, objects = next(nearby(self.world_scene, self.online_by_char_name.values(),
                                               self.preview_sight_radius, entry=(session, spawn_xyz)))
            initial_frames += 2 * len(players) + sum(1 if obj["kind"] == "still" else 2 for obj in objects.values())
        if len(load_packet) > nt.DEFAULT_MAX_MESSAGE or present + fragments + initial_frames > sender.window:
            raise ValueError("saved world-entry message exceeds the gateway send window")

    def _note_lobby(self, event: str) -> None:
        self.lobby_counts[event] = self.lobby_counts.get(event, 0) + 1

    def _send_character_preview(self, session: GatewayPeerSession) -> bool:
        if not session.original_client:
            self._queue_encrypted(session, 0, character_preview(session))
            return True
        try:
            blob = self.control_plane.read_v11_save(str(session.character_id))
            if blob is None:
                return False
            saved = decode_player_save(blob, include_character_name=True)
            if saved["identity"] != {"only_id": session.character_id, "account_id": session.account_id}:
                return False
            session.character_name = saved["safe_fields"].get("character_name", session.character_name)
        except (ValueError, OSError):
            return False
        preview = character_preview(session, blob)
        self._queue_encrypted(session, 0, preview)
        self._note_lobby("character_record_sent")
        return True

    def _create_lobby_character(self, session: GatewayPeerSession, body: bytes) -> None:
        try:
            name, career, model, line = nt.decode_gms_create_char_req(body)
            if session.selected_character_id is not None or line != session.gzs_index:
                raise nt.WireError("character creation requires this lobby line")
            save_id = str(session.character_id)
            blob = self.control_plane.read_v11_save(save_id)
            if blob is None:
                level = FIXTURE_LEVEL
                if self.world_scene is not None and self.world_scene.starter_tables is not None:
                    table_manager = self.world_scene.starter_tables.manager
                    table_manager.table(MODEL_TABLE).row(model)
                    table_manager.table(CAREER_TABLE).row(career)
                    level = 0
                appearance = (model, level, career)
                blob = fixture_player_data(replace(session, character_name=name, appearance=appearance))
                self.control_plane.write_v11_save(save_id, blob)
                session.appearance = appearance
            else:
                saved = decode_player_save(blob, include_character_name=True)
                if (saved["identity"] != {"only_id": session.character_id, "account_id": session.account_id}
                        or saved["safe_fields"].get("character_name") != name
                        or saved["safe_atbs"].get("0") != model or saved["safe_atbs"].get("42") != career):
                    raise nt.WireError("the isolated character slot is already occupied")
            session.character_name = name
        except (LookupError, ValueError, OSError):
            self._queue_encrypted(session, 0, b"\x70\x04\x03\x01")
            return
        self._queue_encrypted(session, 0, b"\x70\x04\x03\x00")
        self._queue_encrypted(session, 0, character_preview(session, blob))

    def _training_event(self, event, skill, target, **details):
        if getattr(self.world_scene, "practice_sentries", False):
            self.training_events.append(dict(t=round(time.monotonic(), 3), event=event, skill=skill,
                                             target=target, **details))

    def _dispatch_world(self, session: GatewayPeerSession, body: bytes) -> None:
        if not session.in_world:
            return
        if session.original_client and body:
            opcode = body[0]
            variant = body[1] if opcode in (0x29, 0x48, 0x4A) and len(body) > 1 else None
            character_flag = (opcode, variant, len(body))
            if opcode == 0x4A and variant in (2, 10) and len(body) >= 6:
                key, target = struct.unpack_from("<HH", body, 2)
                self._training_event("request", key, target, task=variant, length=len(body))
                if len(body) == 52 and variant == 2 and getattr(self.world_scene, "practice_sentries", False):
                    x, _, z, area = struct.unpack_from("<fffQ", body, 28)
                    if math.isfinite(x) and math.isfinite(z):
                        self.training_events[-1].update(origin=[round(x, 3), round(z, 3)], area=hex(area))
            body_hex = None
            if self.capture_world_actions and (
                    (opcode, len(body)) in ((0x29, 9), (0x47, 2), (0x49, 3), (0x4A, 28), (0x4A, 52))
                    or character_flag == (0x48, 2, 8)):
                body_hex = body.hex()
            session.world_request_sequence += 1
            if not (self.capture_world_actions and character_flag == (0x48, 0, 8)):
                session.recent_world_requests.append((session.world_request_sequence, opcode, variant, len(body), body_hex))
        if session.original_client and self.preview_world_entry and self.world_scene is not None:
            if len(body) == 9 and body[:2] == b"\x29\x23" and session.saved_entry_blob is not None:
                self._cancel_player_buff(session, struct.unpack_from("<H", body, 2)[0])
                return
            if self._field_combat_enabled(session) and len(body) == 9 and body[:2] == b"\x29\x1b":
                mode, = struct.unpack_from("<H", body, 2)
                if mode == 0:
                    self._return_from_death(session)
                elif mode == 1 and session.revival_offer is not None:
                    self._return_from_death(session, offer=session.revival_offer)
                elif mode == 4:
                    session.revival_offer = None
                return
            if (self._field_combat_enabled(session) and session.saved_entry_blob is not None
                    and body[:2] in (b"\x4a\x04", b"\x4a\x07", b"\x29\x0b", b"\x48\x02")
                    and read_player_attributes(session.saved_entry_blob).get(7) == 0):
                return
            if len(body) == 8 and body[:2] == b"\x48\x02":
                self._change_expression(session, *struct.unpack_from("<HH", body, 2))
                return
            if ((len(body) == 9 and body[:2] in (b"\x29\x8d", b"\x29\x8e"))
                    or (len(body) in (28, 52) and body[:2] == b"\x4a\x0a")):
                self._soldier_command(session, body)
                return
            if len(body) == 52 and body[:2] == b"\x4a\x02":
                self._start_trial_cast(session, body)
                return
            if len(body) == 3 and body[0] == 0x49:
                target, = struct.unpack_from("<H", body, 1)
                if target == 0 or target in session.preview_visible:
                    actor = self.world_scene.player_auto_ids[session.character_id]
                    chasing = session.trial_approach is not None and session.trial_approach.target == target
                    pending = session.pending_trial_cast
                    buffered = pending.next_skill_task if pending else None
                    confirmed = target != 0 and buffered is not None and buffered.target in (0, target)
                    if not chasing and not confirmed and (session.trial_repeat is None or session.trial_repeat[1] != target):
                        self._interrupt_trial_cast(session, basic_only=True)
                    self._queue_world_preview(session, struct.pack("<BBHH", 0x71, 0x86, actor, target))
                return
            if len(body) == 9 and body[:2] == b"\x29\x0e":
                self._collect_trial_loot(session)
                return
            if len(body) == 9 and body[:2] == b"\x29\x0b":
                position, target = struct.unpack_from("<HH", body, 2)
                self._start_item_use(session, position, target, body[8])
                return
            if len(body) == 9 and body[:2] == b"\x29\x0a":
                source, destination, quantity = struct.unpack_from("<HHH", body, 2)
                if (destination == EQUIP_BOX or source // ITEM_POSITION_STRIDE == EQUIP_BOX
                        or destination // ITEM_POSITION_STRIDE == EQUIP_BOX):
                    self._move_equipment(session, source, destination)
                else:
                    self._move_inventory(session, source, destination, quantity)
                return
            if len(body) == 9 and body[:2] == b"\x29\x2c":
                self._toggle_avatar(session, *struct.unpack_from("<HH", body, 2))
                return
            if len(body) == 2 and body[0] == 0x47 and body[1] <= 6:
                method = body[1]
                auto_id = self.world_scene.player_auto_ids[session.character_id]
                if method == 6:
                    # Temporary action, independent of the base gait.
                    self._queue_world_preview(session, struct.pack("<BBHB", 0x71, 0x84, auto_id, method))
                elif method != session.move_method:
                    motion = session.trial_approach.motion if session.trial_approach else session.manual_motion
                    if motion is not None and not motion.skill_movement:
                        try:
                            self._advance_ground_motion(session, motion, time.monotonic())
                        except (LookupError, ValueError, OSError):
                            return
                    session.move_method = method
                    if motion is not None and not motion.skill_movement:
                        model = read_player_attributes(session.saved_entry_blob)[0]
                        motion.speed = self._ground_speed(session, self.world_scene.trial_combat, model)
                    for peer in self._combat_viewers(session, auto_id):
                        self._send_move_method(peer, auto_id, method)
                return
            if len(body) == 9 and body[:2] == b"\x29\x1c":
                self._queue_world_preview(session, encode_scene_ui(8, (0, 0, 0)))
                return
            if len(body) == 9 and body[:2] == b"\x29\x00":
                self._end_novice_dialog(session)
                return
        if len(body) == 9 and body[:2] == b"\x29\x02":
            quest_id, selection = struct.unpack_from("<HH", body, 2)
            state = session.scene_script
            if (state is not None and quest_id == TRIAL_QUEST and selection == 0
                    and state.flags.get(TUTORIAL_STEP) in (3, 4)):
                state.trial_quest_requested = True
            return
        if len(body) == 9 and body[:2] == b"\x29\x06":
            quest_id, selection = struct.unpack_from("<HH", body, 2)
            state = session.scene_script
            if (state is not None and quest_id == WELCOME_QUEST and selection == 0
                    and state.flags.get(TUTORIAL_STEP) in (1, 2)
                    and self.world_scene.entry_script.near_teacher(session.position_xyz)):
                state.direct_quest_requested = True
            elif state is not None and quest_id == TRIAL_QUEST and selection == 0:
                state.trial_completion_requested = True
            return
        if body.startswith(b"\x4A") and len(body) == 28:
            task = nt.decode_world_task(body)
            if session.posture and task["task"] in (0, 4, 7):
                return
            if task["task"] == 1 and session.scene_script is not None:
                scene_script = self.world_scene.entry_script
                if task["wpara"] == scene_script.teacher_id and scene_script.near_teacher(session.position_xyz):
                    self._end_novice_dialog(session)
                    session.talker_id = task["wpara"]
                    self._queue_world_preview(session, encode_scene_ui(4, (3, 291, session.talker_id)))
            elif task["task"] == 7 and self.world_scene is not None:
                self._open_trial_loot(session, task["wpara"], time.monotonic())
            elif task["task"] == 4:
                combat = getattr(self.world_scene, "trial_combat", None)
                if (GOURD_COVER in session.timed_buffs
                        or combat and blocks_motion(combat, session.timed_buffs, time.monotonic())):
                    self._sync_ground_stop(session)
                    return
                policy = self._cast_motion_policy(session.pending_trial_cast, time.monotonic())
                if policy == "locked":
                    self._correct_cast_move(session, predicted=bool(body[4]))
                    return
                origin = session.position_xyz
                y = task["y"]
                if self.world_scene is not None:
                    try:
                        target = (task["x"], y, task["z"])
                        if session.original_client and self.preview_world_entry:
                            xyz = self.world_scene.move_position(session, target)
                            combat = getattr(self.world_scene, "trial_combat", None)
                            if (combat is not None and self.position_worker is not None
                                    and session.rust_position is not None and session.saved_entry_blob is not None):
                                self._begin_manual_motion(session, combat, xyz, echo=not body[4], policy=policy)
                                return
                        else:
                            xyz = self.world_scene.ground_position(session, target)
                            if self.preview_sight_radius is not None:
                                self.world_scene.preview_navigation_id(xyz)
                        if self.position_worker is not None:
                            session.rust_position = self.position_worker.move(
                                session.character_id, session.rust_position, xyz)
                            xyz = list(session.rust_position.xyz)
                    except (LookupError, ValueError) as error:
                        if isinstance(error, PositionWorkerError):
                            self.stats["rust_position_rejections"] += 1
                        return
                    self.world_scene.update_member(session, xyz)
                    session.position_xyz = xyz
                elif self.terrain_lookup is not None:
                    try:
                        y = float(self.terrain_lookup(session.scene_id, task["x"], task["z"]))
                    except Exception:
                        pass
                if self.world_scene is None:
                    session.position_xyz = [float(task["x"]), float(y), float(task["z"])]
                self._cancel_actions_for_motion(session)
                if (origin[0], origin[2]) != (session.position_xyz[0], session.position_xyz[2]):
                    session.yaw = world_heading(origin, session.position_xyz)
                session.moving = True
                session.moves_applied += 1
                if session.talker_id is not None and not self.world_scene.entry_script.near_teacher(session.position_xyz):
                    self._end_novice_dialog(session)
                self._refresh_preview_sight()
            elif task["task"] == 0:
                if self._cast_motion_policy(session.pending_trial_cast, time.monotonic()) == "locked":
                    return
                if session.trial_approach is not None:
                    self._interrupt_trial_cast(session)
                if session.manual_motion is not None:
                    # A stop may be received before the poll that consumes the last run steps.
                    try:
                        if self._advance_ground_motion(session, session.manual_motion, time.monotonic()):
                            session.moves_applied += 1
                    except (LookupError, ValueError, OSError) as error:
                        if isinstance(error, PositionWorkerError):
                            self.stats["rust_position_rejections"] += 1
                    self._end_manual_leg(session, time.monotonic())
                    self._sync_ground_stop(session)
                session.moving = False
            return

        if body.startswith(b"\x2C\x01") and len(body) == 6:
            _ping = nt.decode_world_return_to_selection(body)
            self._persist_session_leave(session, opcode=RETURN_CHAR_SELECT_OPCODE)
            self._queue_encrypted(session, 0, nt.encode_gms_endgame_reply(True))

    def _toggle_avatar(self, session, position, flag):
        tables = self.world_scene.starter_tables
        if tables is None or session.saved_entry_blob is None or AVATAR_TOGGLES.get(flag) != position:
            return
        try:
            enabled = flag not in read_player_bit_flags(session.saved_entry_blob)
            updated = update_player_bit_flags(session.saved_entry_blob, {flag: enabled})
            self._publish_equipment_change(session, updated, [encode_player_bit_flag(flag, enabled)])
        except (LookupError, ValueError, OSError):
            return

    def _change_expression(self, session, action, requested_target):
        if (self.position_worker is None or session.rust_position is None or session.saved_entry_blob is None
                or session.pending_trial_cast is not None or session.pending_item_use is not None
                or session.trial_approach is not None or session.manual_motion is not None
                or session.social_action is not None or self._item_feedback_pending(session)):
            return
        config = self.world_scene.idle_actions.get(action)
        if session.in_fight and config is not None:
            return
        social = self.world_scene.social_actions.get(action) if config is None else None
        if config is None and social is None:
            return
        unlock = (social if social is not None else config)[0]
        try:
            atbs = read_player_attributes(session.saved_entry_blob)
            if (atbs.get(7, 0) <= 0
                    or (unlock and unlock not in read_player_bit_flags(session.saved_entry_blob))):
                return
            viewers = self.position_worker.expression_viewers(session.character_id, session.rust_position, action)
            if social is not None:
                self._begin_social_action(session, social, requested_target, viewers, atbs[0])
                return
        except (LookupError, ValueError):
            return
        _, params = config
        actor = self.world_scene.player_auto_ids[session.character_id]
        active = session.idle_movement
        session.idle_movement = None if active is not None and active[:4] == params[:4] else params
        for peer in self.online_by_char_name.values():
            if peer.character_id in viewers and (peer is session or peer.preview_visible.get(actor) == "player"):
                peer.pending_idle_movements[actor] = session.idle_movement

    def _social_viewers(self, session, actor, viewers):
        return (peer for peer in self.online_by_char_name.values()
                if peer.character_id in viewers and (peer is session or peer.preview_visible.get(actor) == "player"))

    def _begin_social_action(self, session, config, requested_target, viewers, model):
        _, skill, duration, reach = config
        actor = self.world_scene.player_auto_ids[session.character_id]
        target, xyz, navigation, template = self.world_scene.social_target(requested_target, session)
        if target != actor:
            combat = self.world_scene.trial_combat
            target_radius = combat.character_size(template) if template is not None else 0
            in_range, _ = self.position_worker.ground_cast(session.position_xyz, xyz, combat.character_size(model),
                                                          target_radius, reach, 0)
            if not in_range:
                return
        clearing = session.idle_movement is not None and not session.in_fight
        sender = session.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) + 1 + clearing > sender.window:
            return
        yaw = session.yaw if target == actor else world_heading(session.position_xyz, xyz)
        seed = secrets.randbits(32)
        packet = encode_skill_start(actor, skill, target, 0, seed, yaw, xyz[0], xyz[2], navigation)
        notified = set()
        for peer in self._social_viewers(session, actor, viewers):
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) + 1 + clearing > sender.window:
                if clearing:
                    peer.pending_idle_movements[actor] = None
                continue
            if clearing:
                peer.pending_idle_movements.pop(actor, None)
                self._queue_world_preview(peer, encode_idle_movement(actor, None))
            self._queue_world_preview(peer, packet)
            notified.add(peer.character_id)
        if clearing:
            session.idle_movement = None
        session.yaw = yaw
        session.action_seed = seed
        session.social_action = SocialAction(time.monotonic() + duration * STEP_SECONDS, seed, yaw,
                                             frozenset(notified))

    def _interrupt_social_action(self, session):
        active = session.social_action
        if active is None:
            return
        session.social_action = None
        if time.monotonic() >= active.ends_at:
            return
        actor = self.world_scene.player_auto_ids[session.character_id]
        packet = encode_skill_stop(actor, active.seed, active.yaw)
        for peer in self._social_viewers(session, actor, active.viewers):
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, packet)

    def _send_move_method(self, peer, actor, method):
        sender = peer.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
            peer.pending_move_methods[actor] = method
            return
        peer.pending_move_methods.pop(actor, None)
        self._queue_world_preview(peer, struct.pack("<BBHB", 0x71, 0x84, actor, method))

    def _poll_idle_movements(self):
        for session in self.online_by_char_name.values():
            for actor, method in tuple(session.pending_move_methods.items()):
                self._send_move_method(session, actor, method)
            if not session.pending_idle_movements:
                continue
            own = self.world_scene.player_auto_ids.get(session.character_id)
            sender = session.senders[0]
            for actor, state in tuple(session.pending_idle_movements.items()):
                if actor == own or session.preview_visible.get(actor) == "player":
                    if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                        break
                    self._queue_world_preview(session, encode_idle_movement(actor, state))
                del session.pending_idle_movements[actor]

    def _set_fight_status(self, session, active, *, reserved=None):
        if session.in_fight == active:
            return
        session.in_fight = active
        motion = session.manual_motion
        if motion and not motion.skill_movement and session.saved_entry_blob is not None:
            model = read_player_attributes(session.saved_entry_blob)[0]
            motion.speed = self._ground_speed(session, self.world_scene.trial_combat, model)
        actor = self.world_scene.player_auto_ids[session.character_id]
        packet = encode_fight_status(actor, active)
        for peer in self.online_by_char_name.values():
            if peer is not session and peer.preview_visible.get(actor) != "player":
                continue
            sender = peer.senders[0]
            held = reserved.get(peer.character_id, 0) if reserved is not None else 0
            if nt.seq_distance(sender.next_sequence, sender.base) + held < sender.window:
                peer.pending_fight_status.pop(actor, None)
                self._queue_world_preview(peer, packet)
            else:
                peer.pending_fight_status[actor] = active
            if session.idle_movement is not None:
                peer.pending_idle_movements[actor] = None if active else session.idle_movement

    def _poll_fight_status(self):
        if self.position_worker is None:
            return
        now = time.monotonic()
        for session in self.online_by_char_name.values():
            own = self.world_scene.player_auto_ids[session.character_id]
            sender = session.senders[0]
            if (session.in_fight and now >= session.fight_check_after and own not in session.pending_fight_status
                    and session.pending_trial_cast is None and session.social_action is None
                    and session.rust_position is not None):
                session.fight_check_after = now + 6 * STEP_SECONDS
                try:
                    if not self.position_worker.settle_fight(session.character_id, session.rust_position):
                        self._set_fight_status(session, False)
                except PositionWorkerError:
                    self.stats["rust_fight_rejections"] += 1
            for actor, active in tuple(session.pending_fight_status.items()):
                if actor == own or session.preview_visible.get(actor) == "player":
                    if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                        break
                    self._queue_world_preview(session, encode_fight_status(actor, active))
                del session.pending_fight_status[actor]

    def _combat_viewers(self, session, actor):
        yield session
        for peer in self.online_by_char_name.values():
            if peer is not session and peer.preview_visible.get(actor) == "player":
                yield peer

    @staticmethod
    def _state_slot(session, *, required=True):
        # CStateMngBase has one 1..100 ID table per character. Reusing the
        # sword slot for resonance makes the client ignore its add packet.
        occupied = {serial for serial, _ in session.timed_buffs.values()}
        if session.sword_state:
            occupied.add(session.sword_state[1])
        if session.seal_group:
            occupied.add(session.seal_serial)
        if session.self_group:
            occupied.add(session.self_serial)
        session.state_cursor, chosen = combat_rules.next_serial(session.state_cursor, occupied)
        if required and chosen is None:
            raise ValueError("player state table full")
        return chosen

    def _gain_sword(self, session, count=1):
        group = session.sword_state[0] if session.sword_state else 63
        if group + count < 63:
            raise ValueError("insufficient flying swords")
        session.sword_state = (min(group + count, 66), self._state_slot(session)) if group + count > 63 else None
        actor = self.world_scene.player_auto_ids[session.character_id]
        for peer in self._combat_viewers(session, actor):
            peer.pending_sword_states[actor] = session.sword_state

    def _broadcast_rage(self, session):
        actor = self.world_scene.player_auto_ids[session.character_id]
        attrs = read_player_attributes(session.saved_entry_blob)
        ratio = attrs.get(9, 0) * 100 // max(1, attrs[14])
        packet = struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 10, ratio, 0, 0, 0, 0)
        for peer in self._combat_viewers(session, actor):
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, packet)

    def _change_rage(self, session, delta):
        atbs = read_player_attributes(session.saved_entry_blob)
        if atbs.get(33) != 2 or atbs.get(7, 0) <= 0:
            return True
        before = atbs.get(9, 0)
        after = max(0, min(atbs[14], before + delta))
        if before == after:
            return True
        sender = session.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) + 2 > sender.window:
            return False
        self._checkpoint_trial_save(session, update_player_attribute(session.saved_entry_blob, 9, after))
        self._queue_world_preview(session, encode_player_attribute(9, after))
        self._broadcast_rage(session)
        return True

    def _prime_training_attributes(self, session, actor):
        # Login traffic starts while the client is still resetting its UI.
        # Wait for the first accepted cast, before its first impact.
        if (not session.needs_training_baseline or session.pending_trial_cast is None
                or not session.pending_trial_cast.started):
            return
        # Both tables define 16418 -> 18425 as an invisible empty state.
        # Refresh the owner's UI only. The ordered pair never enters combat
        # state, the save or other players' views.
        if session.timed_buffs or session.sword_state or session.seal_group or session.self_group:
            session.needs_training_baseline = False
            return
        sender = session.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) + 2 > sender.window:
            return
        state = 16418, self._state_slot(session)
        self._queue_world_preview(session, encode_sword_state(actor, state, remove=False, duration=-2))
        self._queue_world_preview(session, encode_sword_state(actor, state, remove=True))
        session.needs_training_baseline = False
        self._training_event("attribute_baseline", session.pending_trial_cast.skill_id, actor, serial=state[1])

    def _poll_resource_recovery(self):
        combat = self.world_scene.trial_combat if self.world_scene is not None else None
        if combat is None:
            return
        now = time.monotonic()
        frame = int(now / STEP_SECONDS)
        for session in self.online_by_char_name.values():
            if not session.in_world or session.saved_entry_blob is None:
                continue
            actor = self.world_scene.player_auto_ids[session.character_id]
            self._prime_training_attributes(session, actor)
            second = (frame + actor) // round(1 / STEP_SECONDS)
            previous = session.recovery_second
            if previous is None or session.revive_at is not None:
                session.recovery_second = second
                continue
            if second <= previous:
                continue
            pending = session.pending_trial_cast
            guarding = session.guard_since is not None
            try:
                updated, packets = combat.recover(
                    session.saved_entry_blob, actor, previous, second, fighting=session.in_fight,
                    guarding=guarding, idle=not (session.moving or pending or session.social_action),
                    hp_bonus=health_bonus(combat, session),
                    mana_bonus=modifier(combat, session.timed_buffs, 0, 24),
                    states=session.timed_buffs)
                if packets:
                    sender = session.senders[0]
                    if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                        continue
                    self._checkpoint_trial_save(session, updated)
                    for packet in packets:
                        self._queue_world_preview(session, packet)
                        if packet[1] == 0x85:
                            self._broadcast_npc_action(actor, packet)
                session.recovery_second = second
            except (LookupError, ValueError, OSError):
                self.stats["recovery_rejections"] = self.stats.get("recovery_rejections", 0) + 1

    def _poll_rage(self, session, combat, now):
        if session.saved_entry_blob is None or session.appearance[2] not in (1, 2):
            return
        actor = self.world_scene.player_auto_ids[session.character_id]
        period = (int(now / STEP_SECONDS) + actor) // round(3 / STEP_SECONDS)
        if session.rage_period is not None and period > session.rage_period and not session.in_fight:
            if not self._change_rage(session, -5 * (period - session.rage_period)):
                return
        session.rage_period = period
        if session.fury_tick is not None:
            effect = combat.skills[FURY_SKILL].fury
            while session.fury_tick <= min(now, session.seal_until):
                if not self._change_rage(session, effect.gain):
                    return
                session.fury_tick += effect.interval
            if session.fury_tick > session.seal_until:
                session.fury_tick = None

    def _poll_sword_states(self):
        for session in self.online_by_char_name.values():
            if not session.pending_sword_states:
                continue
            sender = session.senders[0]
            for actor, state in tuple(session.pending_sword_states.items()):
                previous = session.visible_sword_states.get(actor)
                needed = int(previous is not None) + int(state is not None)
                if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
                    break
                if previous is not None:
                    self._queue_world_preview(session, encode_sword_state(actor, previous, remove=True))
                if state is None:
                    session.visible_sword_states.pop(actor, None)
                else:
                    self._queue_world_preview(session, encode_sword_state(actor, state, remove=False))
                    session.visible_sword_states[actor] = state
                del session.pending_sword_states[actor]

    def _restore_vigour(self, session, amount):
        attrs = read_player_attributes(session.saved_entry_blob)
        current = attrs.get(25, 0)
        value = min(current + amount, attrs[26])
        if value <= current:
            return True
        sender = session.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) + 2 > sender.window:
            return False
        updated = update_player_attribute(session.saved_entry_blob, 25, value)
        self._checkpoint_trial_save(session, updated)
        actor = self.world_scene.player_auto_ids[session.character_id]
        self._queue_world_preview(session, encode_player_attribute(25, value))
        packet = struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 0x2A, value * 100 // attrs[26], 0, 0, 0, 0)
        self._queue_world_preview(session, packet)
        self._broadcast_npc_action(actor, packet)
        return True

    def _sync_seal(self, session, now):
        if now >= session.seal_until:
            session.seal_group = 0
        if session.seal_serial:
            self._sync_player_state(session, session.seal_group, session.seal_serial, session.seal_until - now,
                                    "visible_seals")
        if now >= session.self_until:
            session.self_group = 0
        if session.self_serial:
            self._sync_player_state(session, session.self_group, session.self_serial, session.self_until - now,
                                    "visible_self_states")

    def _sync_player_state(self, session, group, serial, remaining, collection):
        actor = self.world_scene.player_auto_ids[session.character_id]
        state = (group, serial) if group else None
        for peer in self._combat_viewers(session, actor):
            visible = getattr(peer, collection)
            previous = visible.get(actor)
            if previous == state:
                continue
            sender = peer.senders[0]
            needed = int(previous is not None) + int(state is not None)
            if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
                continue
            if previous is not None:
                self._queue_world_preview(peer, encode_sword_state(actor, previous, remove=True))
                del visible[actor]
            if state is not None:
                duration = math.ceil(remaining)
                self._queue_world_preview(peer, encode_sword_state(actor, state, remove=False, duration=duration))
                visible[actor] = state

    def _broadcast_trial_start(self, session, pending):
        actor = self.world_scene.player_auto_ids[session.character_id]
        pending.method_since = time.monotonic()
        if pending.dispels:
            pending.dispels.enter(self.world_scene.trial_combat, session.timed_buffs,
                                  pending.packet[8] & 0x7F, pending.method_since)
        self._training_event("start", pending.skill_id, pending.target, method=pending.packet[8])
        if pending.mobile_cast and (not pending.facing or session.manual_motion is not None):
            # Movement may have changed direction between the request and a method jump.
            pending.packet = pending.packet[:13] + struct.pack("<H", session.yaw) + pending.packet[15:]
            if pending.skill_id in SELF_SKILLS and pending.aim is None and session.manual_motion is not None:
                x, _, z = session.position_xyz
                nav = self.world_scene.preview_navigation_id(session.position_xyz)
                pending.packet = pending.packet[:15] + struct.pack("<ffQ", x, z, nav)
        # Preserve server indexing for subsequent method timing and hit tests.
        # Frame-zero jumps carry a plain nonzero slot. Later explicit
        # transitions preserve the separate high bit.
        packet = pending.packet
        if packet[8]:
            index = packet[8] & 0x7f
            slots = getattr(self.world_scene, "client_method_slots", {})
            slot = slots.get((pending.skill_id, index), index)
            packet = packet[:8] + bytes(((packet[8] & 0x80) | slot,)) + packet[9:]
        for peer in self._combat_viewers(session, actor):
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, packet if peer.original_client else pending.packet)

    @staticmethod
    def _end_manual_leg(session, now):
        motion = session.manual_motion
        if motion is not None and not motion.skill_movement:
            session.stopped_leg = (now, motion, tuple(session.position_xyz))
        session.manual_motion = None

    def _cast_origin(self, session, task, now):
        # SCTS_CHA_CurTask +28 is the caster position. +8 belongs to the aim.
        # Consume movement due before the world poll, then reconcile a client
        # step only on the current walkable leg. Never rewind a stale request.
        motion = session.manual_motion
        if (motion is not None and motion.skill_movement) or session.rust_position is None:
            return
        try:
            if motion is not None and self._advance_ground_motion(session, motion, now):
                self._end_manual_leg(session, now)
                session.moving = False
                session.moves_applied += 1
            here = tuple(session.position_xyz)
            pos = task["position"]
            dx, dz = pos[0] - here[0], pos[2] - here[2]
            distance = math.hypot(dx, dz)
            if not task["area_id"] or distance < .0001:
                return
            # Receive also checks +28 after a stop or a locally predicted turn.
            # The native limit is speed * (logic FPS + 3), irrespective of the
            # presence of a server-side movement target.
            horizon = 1000 // LOGIC_STEP_MS + 3
            if motion is None:
                # A stop and the next cast can arrive together. Do not accept
                # an old sample from the stretch we have just walked over.
                if session.stopped_leg is not None:
                    stopped, leg, end = session.stopped_leg
                    if here == end and 0 <= now - stopped <= horizon * STEP_SECONDS:
                        vx, vz = here[0] - leg.origin[0], here[2] - leg.origin[2]
                        length = math.hypot(vx, vz)
                        if (length and 0 < -(dx * vx + dz * vz) / length <= length + .001
                                and abs(dx * vz - dz * vx) / length <= leg.speed):
                            return
                model = read_player_attributes(session.saved_entry_blob)[0]
                speed = self._ground_speed(session, self.world_scene.trial_combat, model)
            else:
                speed = motion.speed
                tx, tz = motion.destination[0] - here[0], motion.destination[2] - here[2]
                length = math.hypot(tx, tz)
                if (not length or not 0 < (dx * tx + dz * tz) / length <= length + .001
                        or abs(dx * tz - dz * tx) / length > speed):
                    return
            if distance > speed * horizon:
                return
            point = self.world_scene.move_position(session, pos)
            point, nav = self.world_scene.straight_ground_move(session, here, point)
            if nav != task["area_id"] or math.dist(point[::2], pos[::2]) > .001:
                return
            self._commit_ground_position(session, point)
            if motion is not None:
                motion.travelled = math.dist(motion.origin[::2], session.position_xyz[::2])
            self._training_event("cast_position", task["skill_id"], task["target_id"], distance=round(distance, 3),
                                 running=motion is not None)
        except (LookupError, ValueError, OSError) as error:
            if isinstance(error, PositionWorkerError):
                self.stats["rust_position_rejections"] += 1

    def _buffer_trial_cast(self, session, combat, task, body, at=None):
        key, target = task["skill_id"], task["target_id"]
        recipient = self._trial_target(session, combat, key, target) if target else None
        soldier = session.soldier.actor if key in (DETONATE, KING_STRIKE) and session.soldier else None
        session.pending_trial_cast.next_skill_task = BufferedSkill(
            body, target, recipient.generation if recipient is not None else None, soldier, at, session.ride)
        session.trial_repeat = None

    def _start_trial_cast(self, session, request: bytes | BufferedSkill):
        queued = request if isinstance(request, BufferedSkill) else None
        body = queued.body if queued else request
        try:
            task = nt.decode_world_skill_task(body)
        except nt.WireError:
            self._training_event("invalid_task", 0, 0)
            return
        session.last_trial_request = task["skill_id"], task["target_id"]
        # STaskUnit::Is includes the command and aim, not the client's newer
        # position sample or timestamp. A held key can repeat just before 0x88.
        task["request_key"] = body[:28]
        pending = session.pending_trial_cast
        if pending is not None and not pending.started and pending.request_key == task["request_key"]:
            return
        combat = self.world_scene.trial_combat
        now = time.monotonic()
        if combat is not None and session.saved_entry_blob is not None:
            skill = combat.skills.get(task["skill_id"])
            role = getattr(combat, "skill_seats", {}).get(task["skill_id"], (0, False))[0]
            if role > 9 and (not session.ride or role > 18 or session.ride.seat != role - 9):
                return  # Receive drops commands from the wrong seat before SetCurTask.
            reason = ride_rejection(combat, session.ride, task["skill_id"])
            if reason or (queued and queued.ride is not session.ride):
                self._send_trial_cast_failure(session, reason or 0x93, release_intent=True)
                return
            if session.posture or blocks_cast(combat, session.timed_buffs, now,
                                               getattr(combat, "cast_exceptions", {}).get(task["skill_id"], ())):
                self._send_trial_cast_failure(session, 0x93, release_intent=True)
                return
            reason = skill_rejection(combat, session.timed_buffs, task["skill_id"], now, session.saved_entry_blob)
            if reason:
                self._send_trial_cast_failure(session, reason, release_intent=True)
                return
            if GOURD_COVER in session.timed_buffs or (task["skill_id"] == 4011 and not any(
                    e.group in session.timed_buffs for chain in combat.fire_layers.values() for e in chain)):
                self._send_trial_cast_failure(session, 0x93, release_intent=True)
                return
            if (skill is not None and not queued and session.trial_approach is None
                    and task["skill_id"] not in getattr(combat, "mobile_skills", ())
                    and (session.pending_trial_cast is None or session.pending_trial_cast.skill_id in BASIC_SKILLS)
                    and skill.cooldown_group not in session.trial_cooldowns):
                self._cast_origin(session, task, now)
            if task["skill_id"] in (4063, 4067):
                victim = combat.crystals.get(task["target_id"])
                point = victim.position if victim is not None else task["aim_xyz"]
                if any(point) and all(math.isfinite(v) for v in point):
                    task["wind_yaw"] = world_heading(session.position_xyz, point)
            if task["skill_id"] in SELF_SKILLS or task["skill_id"] in GROUND_SKILLS:
                task["target_id"] = 0
            if task["skill_id"] == ESCAPE and skill is not None:
                # A self-cast has no selected target or mouse destination. Use
                # the actor's yaw and truncate the ray at the last walkable point.
                x, y, z = session.position_xyz
                angle = math.radians(session.yaw - 270)
                step = combat.metres_per_yard
                for i in range(round(skill.reach / step), 0, -1):
                    distance = i * step
                    end = x + distance * math.cos(angle), y, z - distance * math.sin(angle)
                    try:
                        point, nav = self.world_scene.straight_ground_move(session, session.position_xyz, end)
                    except (LookupError, ValueError, OverflowError):
                        continue
                    if math.dist((x, z), point[::2]) <= skill.reach + 1e-4:
                        task["aim"] = GroundAim(point, nav)
                        break
                self._training_event("escape_aim", ESCAPE, 0, yaw=session.yaw, has_point="aim" in task)
            if task["skill_id"] in GROUND_SKILLS:
                point = task["aim_xyz"]
                try:
                    if not all(math.isfinite(v) for v in point):
                        raise ValueError("nonfinite ground aim")
                    resolved, area = self.world_scene.skill_ground(session, point, task["aim_navigation"])
                    task["aim"] = GroundAim(resolved, area)
                    self._training_event("ground", task["skill_id"], 0, requested_y=round(point[1], 3),
                                         requested_area=hex(task["aim_navigation"]), navigation=hex(area),
                                         x=round(resolved[0], 3), y=round(resolved[1], 3), z=round(resolved[2], 3))
                except (LookupError, ValueError, OverflowError):
                    self._send_trial_cast_failure(session, 0x8A, release_intent=True)
                    return
            if task["skill_id"] in (GOURD_HEAL, SOLDIER_HEAL, 3115, 5042) or (task["skill_id"] in HEAL_SKILLS and not task["target_id"]):
                task["target_id"] = self.world_scene.player_auto_ids[session.character_id]
            # SSTC_JM command 0 carries the native task failure reason.
            if skill is None:
                # The client labels 0x94 "target does not exist". An unavailable
                # executor for a learned skill on a visible target is a skill failure.
                target_visible = session.preview_visible.get(task["target_id"]) in ("npc", "player")
                learned = read_player_skills(session.saved_entry_blob).get(task["skill_id"], 0)
                unavailable = bool(target_visible and learned)
                self._send_trial_cast_failure(session, 0x93 if unavailable else 0x94, release_intent=unavailable)
                return
            if queued is not None:
                if queued.generation is not None:
                    target = self._trial_target(session, combat, task["skill_id"], queued.target)
                    if target is None or target.generation != queued.generation:
                        self._send_trial_cast_failure(session, 0x94, release_intent=True)
                        return
                if queued.soldier_actor is not None and (
                        session.soldier is None or session.soldier.actor != queued.soldier_actor):
                    self._send_trial_cast_failure(session, 0x93, release_intent=True)
                    return
            pending = session.pending_trial_cast
            # Input can arrive after recovery but before the next world tick.
            # An expired action must not consume a fresh request as a busy error.
            if (pending is not None and pending.skill_id not in BASIC_SKILLS
                    and pending.end_at is not None and now >= pending.end_at
                    and pending.next_skill_task is None):
                if pending.dispels:
                    pending.dispels.advance(combat, session.timed_buffs, pending.end_at, handoff=True)
                session.pending_trial_cast = pending = None
            incoming = getattr(combat, "motion_methods", {}).get(task["skill_id"])
            can_break = (incoming[0][1] & 0x8000 if incoming
                         else task["skill_id"] in (GUARD_SKILL, DODGE_SKILL))
            if pending is not None and can_break and pending.skill_id != task["skill_id"]:
                reason = self._trial_cast_rejection(session, combat, task)
                if reason is not None:
                    self._send_trial_cast_failure(session, reason)
                    return
                self._interrupt_trial_cast(session, break_method=True)
                pending = None
            if pending is not None and pending.started and pending.skill_id not in BASIC_SKILLS:
                flags, boundary = self._active_method(pending, combat, now)
                # SetCurTask compares skill IDs only on the two BreakSkill paths.
                # ClearLastSkill (bit 1) also accepts another cast of the same skill.
                immediate = bool(flags & 0x10000 and pending.skill_id != task["skill_id"])
                buffered = bool(flags & 2 and not (can_break or flags & 0x10000))
                if immediate or buffered:
                    if buffered and pending.end_at is not None:
                        boundary = min(boundary, pending.end_at)
                    reason = self._trial_cast_rejection(session, combat, task,
                                                        ready_at=boundary if buffered else None)
                    if reason is not None and not (reason == 0x8A and skill.auto_approach):
                        self._send_trial_cast_failure(session, reason)
                        return
                    if immediate:
                        self._interrupt_trial_cast(session, break_method=True)
                        pending = None
                    else:
                        self._buffer_trial_cast(session, combat, task, body, boundary)
                        self._training_event("buffered", task["skill_id"], task["target_id"],
                                             previous=pending.skill_id, wait_ms=round(1000 * (boundary - now)))
                        return
            if pending is not None and pending.skill_id in RANGED_BASICS:
                if session.trial_repeat == (task["skill_id"], task["target_id"]):
                    return
                reason = self._trial_cast_rejection(session, combat, task)
                if reason not in (None, 0x8A):
                    self._send_trial_cast_failure(session, reason)
                    return
                self._interrupt_trial_cast(session, basic_only=True)
                pending = None
            if pending is not None and pending.skill_id in MELEE_BASICS:
                if session.trial_repeat == (task["skill_id"], task["target_id"]):
                    return
                if task["skill_id"] not in BASIC_SKILLS:
                    reason = self._trial_cast_rejection(session, combat, task)
                    if reason not in (None, 0x8A):
                        self._send_trial_cast_failure(session, reason)
                        return
                    combo = combat.skills[pending.skill_id].melee
                    if pending.started and (pending.melee_lucky
                            or now < pending.start_at + combo.entry_delay
                            or (pending.melee_index == len(combo.stages) - 2 and now >= pending.end_at)):
                        self._buffer_trial_cast(session, combat, task, body)
                        return
                    self._interrupt_trial_cast(session, basic_only=True)
            if session.trial_approach is not None:
                approach = session.trial_approach
                if (approach.skill_id, approach.target, approach.aim) == (task["skill_id"], task["target_id"], task.get("aim")):
                    return
                self._interrupt_trial_cast(session, basic_only=True)
            if (session.pending_trial_cast is not None or session.pending_item_use is not None
                    or session.social_action is not None or self._item_feedback_pending(session)):
                self._send_trial_cast_failure(session, 0x29)
                return
        started = self._begin_trial_cast(session, task, now)
        if not started and combat is not None and session.saved_entry_blob is not None:
            reason = self._trial_cast_rejection(session, combat, task)
            if (reason == 0x8A and skill.auto_approach
                    and self._begin_trial_approach(session, combat, task["target_id"], now, task["skill_id"], task.get("aim"))):
                return
            self._send_trial_cast_failure(session, reason if reason is not None else 0x93, release_intent=True)

    def _trial_target(self, session, combat, skill_id, target):
        if skill_id not in HEAL_SKILLS:
            return combat.crystals.get(target)
        ids = self.world_scene.player_auto_ids
        if ids.get(session.character_id) == target:
            peer = session
        elif session.preview_visible.get(target) == "player":
            peer = next((p for p in self.online_by_char_name.values() if ids.get(p.character_id) == target), None)
        else:
            return None
        if (peer is None or not peer.in_world or peer.saved_entry_blob is None or not peer.position_xyz
                or peer.scene_id != session.scene_id or peer.gzs_index != session.gzs_index):
            return None
        try:
            attrs = read_player_attributes(peer.saved_entry_blob)
            if attrs.get(1) not in combat.levels:
                return None
            if skill_id in REVIVE_SKILLS:
                if (peer is session or peer.revive_at is None or attrs.get(7) != 0
                        or not decode_player_save(peer.saved_entry_blob)["safe_fields"].get("dead_area_id")):
                    return None
            elif attrs.get(7, 0) <= 0:
                return None
            return HealingTarget(peer, peer.client_id, attrs[7], peer.position_xyz, combat.character_size(attrs[0]),
                                 self.world_scene.preview_navigation_id(peer.position_xyz))
        except (LookupError, ValueError):
            return None

    def _trial_cast_rejection(self, session, combat, task, *, ready_at=None):
        skill_id, target = task["skill_id"], task["target_id"]
        reason = ride_rejection(combat, session.ride, skill_id)
        if reason:
            return reason
        reason = skill_rejection(combat, session.timed_buffs, skill_id, time.monotonic(), session.saved_entry_blob)
        if reason:
            return reason
        crystal = task.get("aim") or self._trial_target(session, combat, skill_id, target)
        if skill_id in GROUND_SKILLS:
            if not task.get("aim"):
                return 0x94
        elif skill_id in SELF_SKILLS:
            if target not in (0, self.world_scene.player_auto_ids[session.character_id]):
                return 0x94
        elif (crystal is None or (skill_id not in REVIVE_SKILLS and (crystal.health <= 0) != (skill_id == 5006))
              or (skill_id not in HEAL_SKILLS and session.preview_visible.get(target) != "npc")):
            return 0x94
        if skill_id == 5079 and 8262 in crystal.peer.timed_buffs:
            return 0x93
        skill = combat.skills[skill_id]
        # A buffered task cannot start until the current method finishes.
        # Recheck the actual cooldown, resource and target at that boundary.
        expiry = session.trial_cooldowns.get(skill.cooldown_group)
        if expiry is not None and (ready_at is None or expiry > ready_at + 1e-8):
            return 0x29
        if skill_id in REVIVE_SKILLS and session.in_fight and skill_id in combat.peace_only:
            return 0x93
        at = ready_at if ready_at is not None else time.monotonic()
        if not self._has_swords(session, skill_id) or not can_order(session, skill_id, combat, at):
            return 0x93
        try:
            if not combat.can_cast(session.saved_entry_blob, skill_id, session.timed_buffs,
                                   ride=session.ride):
                learned = combat.learned_skill(session.saved_entry_blob, skill_id)
                if (learned is not None and read_player_attributes(session.saved_entry_blob).get(skill.resource, 0)
                        < combat.resource_cost(session.saved_entry_blob, learned, session.timed_buffs)):
                    return RESOURCE_ERRORS[skill.resource]
                return 0x93
            if skill_id not in SELF_SKILLS and not combat.in_cast_range(session.saved_entry_blob, session.position_xyz, crystal, skill):
                return 0x8A
        except (LookupError, ValueError):
            return 0x93
        return None

    def _send_trial_cast_failure(self, session, reason, *, release_intent=False):
        self._training_event("rejected", *session.last_trial_request, reason=reason)
        sender = session.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
            self._queue_world_preview(session, encode_scene_ui(0, (reason, 0, 0)))
        if (release_intent and session.pending_trial_cast is None and session.trial_approach is None
                and session.pending_item_use is None
                and session.social_action is None and not session.trial_impacts and not self._item_feedback_pending(session)
                and nt.seq_distance(sender.next_sequence, sender.base) < sender.window):
            actor = self.world_scene.player_auto_ids[session.character_id]
            self._queue_world_preview(session, encode_skill_stop(actor, session.action_seed, session.yaw))

    @staticmethod
    def _has_swords(session, skill_id):
        if skill_id not in SWORD_SPENDERS:
            return True
        return bool(session.sword_state and session.sword_state[0] >= (66 if skill_id == ARRAY_SKILL else 64))

    @staticmethod
    def _followup_basic(combat, session, key, target):
        # Do not acquire a bystander from an area hit or break a sleep/hold on the next swing.
        if (target not in combat.crystals or key < 2000 or key in (*HEAL_SKILLS, *SELF_SKILLS,
                *GROUND_SKILLS, *STATE_ONLY, *SOUL_STATES, 5006, 5016, 4064, 2029, 5034)
                or session.manual_motion is not None):
            return None
        basic = next((k for k in BASIC_SKILLS if k in read_player_skills(session.saved_entry_blob)), None)
        return (basic, target) if basic in combat.skills else None

    def _begin_trial_cast(self, session, task, now, *, repeat=False):
        combat = self.world_scene.trial_combat
        if (combat is None or session.saved_entry_blob is None or session.pending_trial_cast is not None
                or session.pending_item_use is not None or session.social_action is not None
                or self._item_feedback_pending(session)):
            return False
        skill_id, target = task["skill_id"], task["target_id"]
        skill = combat.skills.get(skill_id)
        if (ride_rejection(combat, session.ride, skill_id)
                or skill_rejection(combat, session.timed_buffs, skill_id, now, session.saved_entry_blob)):
            return False
        if (session.posture or blocks_cast(combat, session.timed_buffs, now,
                                           getattr(combat, "cast_exceptions", {}).get(skill_id, ()))):
            return False
        if (skill is None or (skill.cooldown_group and skill.cooldown_group in session.trial_cooldowns)
                or not self._has_swords(session, skill_id) or not can_order(session, skill_id, combat, now)):
            return False
        try:
            actor = self.world_scene.player_auto_ids[session.character_id]
            if skill_id in SELF_SKILLS:
                if self._trial_cast_rejection(session, combat, task) is not None:
                    return False
                x, _, z = session.position_xyz
                navigation = self.world_scene.preview_navigation_id(session.position_xyz)
                aim = task.get("aim")
                if aim is not None:
                    x, _, z = aim.position
                result = None, encode_skill_start(actor, skill_id, target, 0, secrets.randbits(31),
                                                  task.get("wind_yaw", session.yaw), x, z,
                                                  aim.navigation if aim else navigation)
            elif skill_id in HEAL_SKILLS or skill_id in GROUND_SKILLS:
                if self._trial_cast_rejection(session, combat, task) is not None:
                    return False
                recipient = task.get("aim") or self._trial_target(session, combat, skill_id, target)
                result = combat.target_packets(session.position_xyz, actor, target, skill_id, skill.mode, recipient,
                                               current_yaw=session.yaw)
                navigation = self.world_scene.preview_navigation_id(session.position_xyz)
            else:
                result = combat.begin(session.saved_entry_blob, session.position_xyz, task, session.preview_visible, actor,
                                      session.timed_buffs, ride=session.ride)
                navigation = (self.world_scene.preview_navigation_id(session.position_xyz)
                              if result is not None and not repeat else None)
        except (LookupError, ValueError):
            return False
        if result is None or not self._has_cast_window(session):
            return False
        facing, cast = result
        if skill_id != GUARD_SKILL:
            self._set_guard(session, None)
        undirected = (skill_id in SELF_SKILLS and "wind_yaw" not in task
                      or skill_id in HEAL_SKILLS and target == actor)
        mobile_cast = skill_id in getattr(combat, "mobile_skills", ())
        send_stop = not repeat and not mobile_cast and (not undirected or session.moving)
        if mobile_cast and session.manual_motion is not None:
            facing = None
        if not mobile_cast:
            self._end_manual_leg(session, now)
            session.moving = False
        announce_at = now if repeat else now + STEP_SECONDS
        start_at = announce_at + (STEP_SECONDS if skill_id in RANGED_BASICS else 0)
        times = SkillTiming(skill.repeat_delay, (skill.release_delay,), skill.cost_delay).start(start_at)
        pending = TrialCast(target, skill_id, announce_at, start_at, times.cost_at,
                            times.releases[0], facing, cast, mobile_cast=mobile_cast)
        rules = getattr(combat, "caster_dispels", {}).get(skill_id)
        if rules:
            pending.dispels = DispelCursor(rules, STEP_SECONDS)
        pending.aim = task.get("aim")
        pending.ride = session.ride
        pending.request_key = task.get("request_key")
        if skill_id in (DETONATE, KING_STRIKE):
            pending.soldier_actor = session.soldier.actor
        if skill_id not in SELF_SKILLS and pending.aim is None:
            pending.generation = recipient.generation if skill_id in HEAL_SKILLS else combat.crystals[target].generation
        session.pending_trial_cast = pending
        contact = getattr(combat, "ride_contacts", {}).get(skill_id)
        if contact:
            session.trial_repeat = (skill_id, target) if contact.repeat else None
        else:
            session.trial_repeat = ((skill_id, target) if skill_id in BASIC_SKILLS
                                    else self._followup_basic(combat, session, skill_id, target))
        if send_stop:
            # GetSendPacket (0x91fcd4) serializes internal stop state 7 as wire mode 8.
            self._training_event("cast_stop", skill_id, target, x=round(session.position_xyz[0], 3),
                                 z=round(session.position_xyz[2], 3), navigation=hex(navigation))
            self._broadcast_trial_move(session, 8, session.position_xyz, navigation, 0.21)
        return True

    def _interrupt_trial_cast(self, session, *, basic_only=False, moving=False, break_method=False):
        if moving:
            self._set_guard(session, None)
        session.trial_repeat = None
        if session.trial_approach is not None:
            if moving:
                session.trial_approach = None
            else:
                self._stop_trial_approach(session)
        pending = session.pending_trial_cast
        if pending is None:
            return
        if basic_only and pending.skill_id not in BASIC_SKILLS:
            pending.next_skill_task = None
            return
        session.pending_trial_cast = None
        if pending.started and pending.dispels:
            pending.dispels.advance(self.world_scene.trial_combat, session.timed_buffs, time.monotonic(),
                                    interrupted=True)
        melee = pending.skill_id in MELEE_BASICS
        if not pending.started or (pending.end_at is not None and not melee and not break_method):
            return
        actor, = struct.unpack_from("<H", pending.packet, 2)
        packet = encode_skill_stop(actor, *struct.unpack_from("<IH", pending.packet, 9))
        for peer in self._combat_viewers(session, actor):
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, packet)

    def _poll_practice_orb(self, combat, now):
        world = self.world_scene
        obj = getattr(world, "practice_orb", None)
        if not obj:
            return
        key = obj["object_id"]
        if world.orb_ready_at:
            if now >= world.orb_ready_at:
                world.refresh_objects[key] = obj
                world.orb_ready_at = 0
                self._trial_sight_pending = True
            return
        for peer in self.online_by_char_name.values():
            if (not peer.in_world or peer.revive_at is not None or not peer.saved_entry_blob
                    or key not in peer.preview_visible or math.dist(peer.position_xyz[::2], obj["position_xz"]) > 1
                    or abs(peer.position_xyz[1] - obj["ground_height"]) > 2):
                continue
            attrs = read_player_attributes(peer.saved_entry_blob)
            if attrs.get(7, 0) <= 0:
                continue
            mana, rage = obj["practice_restore"]
            warrior = attrs.get(33) == 2
            if warrior:
                if not self._change_rage(peer, rage) or attrs.get(9, 0) >= attrs[14]:
                    continue
            else:
                if attrs[42] == 10:
                    continue
                spirit = attrs[5] + flat_equipment_attributes(combat, peer.saved_entry_blob)[2]
                maximum = 10 * primary_stat(combat, peer.timed_buffs, 2, spirit) + attrs.get(13, 0)
                value = min(maximum, attrs[8] + mana)
                sender = peer.senders[0]
                if value <= attrs[8] or nt.seq_distance(sender.next_sequence, sender.base) + 2 > sender.window:
                    continue
                self._checkpoint_trial_save(peer, update_player_attribute(peer.saved_entry_blob, 8, value))
                self._queue_world_preview(peer, encode_player_attribute(8, value))
                actor = world.player_auto_ids[peer.character_id]
                self._broadcast_npc_action(actor, struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 9,
                                                             value * 100 // maximum, 0, 0, 0, 0))
            world.refresh_objects.pop(key, None)
            world.orb_ready_at = now + 5
            self._trial_sight_pending = True
            return

    def _poll_trial_casts(self):
        combat = self.world_scene.trial_combat if self.world_scene is not None else None
        if combat is None:
            return
        now = time.monotonic()
        for actor, crystal in combat.crystals.items():
            if crystal.death_due is not None:
                self._resolve_death_hit(combat, crystal, now)
            if crystal.health and crystal.birth_action and crystal.birth_until is None:
                # Logic consumes slot 6 once per instance, including an
                # unobserved spawn. A new viewer cannot restart it.
                action = crystal.birth_action
                crystal.birth_until = now + action.frames * STEP_SECONDS
                packet = self._direct_action_packet(actor, crystal, action)
                if packet is not None:
                    self._broadcast_npc_action(actor, packet)
            if crystal.push_motion or crystal.push_posture:
                self._advance_npc_push(actor, crystal, now)
            if crystal.airborne_until and now >= crystal.airborne_until:
                crystal.airborne_until = 0
                crystal.launch_height = 0
            if crystal.down_until and now >= crystal.down_until:
                crystal.standing_until = crystal.down_until + 30 * STEP_SECONDS
                crystal.down_until = 0
            if crystal.standing_until and now >= crystal.standing_until:
                crystal.standing_until = 0
            if (crystal.station_home is not None and now >= crystal.return_after
                    and not crystal.down_until and not crystal.standing_until and actor not in combat.sentry_fights):
                self._relocate_trial_target(actor, crystal, *crystal.station_home)
                crystal.station_home = None
            if crystal.training_dummy and crystal.recover_at is not None and now >= crystal.recover_at:
                ticks = 1 + int(now - crystal.recover_at)
                crystal.health = min(crystal.max_health, crystal.health + ticks * 1000)
                crystal.recover_at = None if crystal.health == crystal.max_health else crystal.recover_at + ticks
                ratio = crystal.health_ratio(crystal.health)
                self._broadcast_npc_action(actor, struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 8, ratio, 0, 0, 0, 0))
            crystal.release_exhaustion(now)
            if crystal.recoveries or crystal.shield:
                self._poll_npc_recovery(actor, crystal, now)
            fight = getattr(combat, "sentry_fights", {}).get(actor)
            if fight and fight.marker and now >= fight.marker[1][1]:
                fight.retire_marker(crystal, expired=True)
            for group, (_, until) in tuple(crystal.effects.items()):
                if now >= until and not (crystal.shield and group == crystal.shield.group):
                    if (fight and isinstance(fight.attack, SelfAction) and fight.attack.healing_steps
                            and fight.swing_at is not None and fight.swing_at < until):
                        # A late poll can span both a scheduled heal and the
                        # expiry of its modifier. Keep it local to that cast.
                        fight.expired_for_heal[group] = crystal.effects[group]
                    del crystal.effects[group]
            if crystal.practice_recasts:
                crystal.refresh_practice_buffs(combat.effects_by_group, now)
        # A delayed poll can span a replacement field and the old
        # layer's next loss. Drain the older method events before expiring
        # player timers. Same-frame player logic retains its normal order.
        overdue = {}
        for actor, fight in tuple(getattr(combat, "sentry_fights", {}).items()):
            if not isinstance(fight, SentryFight):
                continue
            if fight.script_chain:
                due = (fight.task.due if fight.task else fight.pending_exit[0].due
                       if fight.pending_exit and fight.swing_at is None else fight.swing_at)
                if (due is not None and due + CONTACT_EPSILON < now
                        and not (fight.task and fight.task.waiting_to_cast)):
                    overdue[actor] = fight
            if actor not in overdue and any(
                    f.due + CONTACT_EPSILON < now and f.attack.orders_timers for f in fight.fields):
                source = combat.crystals.get(actor)
                if source and source.health:
                    self._poll_sentry_fields(combat, actor, source, fight, now, before=now)
        if overdue:
            self._poll_sentries(combat, now, only=overdue)
        for session in self.online_by_char_name.values():
            sender = session.senders[0]
            for actor, expires in tuple(session.dying_soldiers.items()):
                if now >= expires:
                    self.world_scene.refresh_objects.pop(actor, None)
                    del session.dying_soldiers[actor]
                    self._trial_sight_pending = True
            if session.loss_timers and not self._poll_losses(combat, session, now):
                continue
            if session.revive_at is not None and now >= session.revive_at:
                self._return_from_death(session)
            for group, deadline in tuple(session.trial_cooldowns.items()):
                if now + 1e-8 >= deadline and nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                    del session.trial_cooldowns[group]
                    self._queue_world_preview(session, struct.pack("<BBB H II", 0x71, 0xBF, 0, group, 0, 0))
            try:
                self._poll_rage(session, combat, now)
                if session.vigour_tick is not None:
                    _, _, _, interval, amount = combat.vigour
                    while session.vigour_tick <= min(now, session.self_until):
                        if not self._restore_vigour(session, amount):
                            break
                        session.vigour_tick += interval
                    if session.vigour_tick > session.self_until:
                        session.vigour_tick = None
                if session.resonance_tick is not None and session.seal_group == 75:
                    while session.resonance_tick <= min(now, session.seal_until):
                        self._gain_sword(session)
                        session.resonance_tick += combat.resonance[1]
                while session.seal_group and now >= session.seal_until:
                    mark = getattr(combat, "qimen_marks", {}).get(session.seal_group)
                    session.seal_group = mark[1] if mark else 0
                    if session.seal_group:
                        session.seal_serial = self._state_slot(session)
                        session.seal_until += combat.qimen_marks[session.seal_group][2]
                    session.resonance_tick = None
                if session.manual_motion is not None:
                    if self._advance_ground_motion(session, session.manual_motion, now):
                        self._end_manual_leg(session, now)
                        session.moving = False
                        session.moves_applied += 1
                session.fear_walk = FearWalk.current(combat, session.timed_buffs, now, session.fear_walk)
                if (session.fear_walk and session.rust_position is not None and self.position_worker is not None
                        and not (session.manual_motion or session.trial_approach or session.pending_trial_cast
                                 or session.posture or session.revive_at or session.guard_since is not None)
                        and not blocks_motion(combat, session.timed_buffs, now)):
                    point = session.fear_walk.destination(combat, session.position_xyz, secrets.randbelow(360))
                    self._begin_manual_motion(session, combat, point, echo=True)
                if session.trial_approach is not None:
                    self._advance_trial_approach(session, combat, now)
                else:
                    self._advance_trial_cast(session, combat, now)
                if session.soldier is not None:
                    self._advance_soldier(session, combat, now)
                if session.banner is not None:
                    self._advance_banner(session, combat, now)
                if session.orb is not None:
                    self._advance_orb(session, combat, now)
            except (LookupError, ValueError, OSError) as error:
                if isinstance(error, PositionWorkerError):
                    self.stats["rust_position_rejections"] += 1
                if session.manual_motion is not None:
                    session.manual_motion = None
                    self._sync_ground_stop(session)
                if session.trial_approach is not None:
                    self._stop_trial_approach(session)
                    self._send_trial_cast_failure(session, 0x8A, release_intent=True)
                session.pending_trial_cast = None
                session.trial_repeat = None
            while (session.posture and now >= session.posture.until
                   and nt.seq_distance(sender.next_sequence, sender.base) < sender.window):
                self._set_hit_posture(session, session.posture.following(STEP_SECONDS))
            self._sync_seal(session, now)
            self._poll_player_effects(session, combat, now)
            self._poll_method_units(session, combat, now)
            self._poll_trial_impacts(session, combat, now)
        if getattr(combat, "sentry_fights", None) or getattr(combat, "released_units", None):
            if overdue:
                self._poll_sentries(combat, now, skip=overdue)
            else:
                self._poll_sentries(combat, now)
        self._poll_practice_orb(combat, now)
        self._poll_trial_spawns(combat, now)
        self._flush_observed_hits(combat)
        self._sync_npc_effects(combat, now)
        self._sync_npc_posture(combat, now)

    def _sync_npc_push(self, peer, actor, npc):
        posture, motion = npc.push_posture, npc.push_motion
        tag = posture.kind, posture.until
        if peer.visible_posture.get(actor) == tag:
            return
        sender = peer.senders[0]
        if (actor in peer.pending_npc_hits
                or nt.seq_distance(sender.next_sequence, sender.base) + 2 > sender.window):
            peer.missed_push.add(actor)
            return
        self._queue_world_preview(peer, self._posture_packet(actor, posture))
        self._queue_world_preview(peer, struct.pack("<BBHBfffQf", 0x71, 0x81, actor, 8,
                                                   *motion.destination, npc.push_navigation, motion.speed))
        peer.visible_posture[actor] = tag
        peer.missed_push.discard(actor)

    def _sync_npc_posture(self, combat, now):
        for peer in self.online_by_char_name.values():
            sender = peer.senders[0]
            for actor, npc in combat.crystals.items():
                if not npc.health or peer.preview_visible.get(actor) != "npc":
                    peer.visible_posture.pop(actor, None)
                    peer.missed_push.discard(actor)
                    continue
                if npc.push_posture and npc.push_motion:
                    self._sync_npc_push(peer, actor, npc)
                    continue
                if actor in peer.missed_push:
                    if (npc.push_motion or actor in peer.pending_npc_hits
                            or nt.seq_distance(sender.next_sequence, sender.base) >= sender.window):
                        continue
                    # The impulse finished while the observer was blocked. Only
                    # correct the endpoint, never replay a stale impulse.
                    self._queue_world_preview(peer, struct.pack("<BBHBfffQf", 0x71, 0x81, actor, 6,
                                                               *npc.position, npc.navigation, 0))
                    peer.missed_push.discard(actor)
                if npc.push_posture:
                    continue
                status = 5 if npc.airborne_until else 1 if npc.down_until else 2 if npc.standing_until else 0
                until = npc.airborne_until or npc.down_until or npc.standing_until
                previous = peer.visible_posture.get(actor)
                if previous == (status, until) or (previous is None and not status):
                    continue
                if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                    break
                frames = max(1, round((until - now) / STEP_SECONDS)) if status else 0
                # Status 5 carries height and the subsequent ground duration, not flight frames.
                first, second = (npc.launch_height, round((npc.down_until - until) / STEP_SECONDS)) if status == 5 else (frames, 0)
                self._queue_world_preview(peer, struct.pack("<BBHBii", 0x71, 0x8E, actor, status, first, second))
                if status:
                    peer.visible_posture[actor] = status, until
                else:
                    del peer.visible_posture[actor]

    def _flush_observed_hits(self, combat):
        for peer in self.online_by_char_name.values():
            if not peer.pending_npc_hits:
                continue
            sender = peer.senders[0]
            for target, (generation, packets) in tuple(peer.pending_npc_hits.items()):
                npc = combat.crystals.get(target)
                if (npc is not None and npc.generation == generation
                        and peer.preview_visible.get(target) == "npc"):
                    if npc.owner != peer.character_id or npc.looted:
                        packets = tuple(p for p in packets if p[:2] != b"\x71\x8d")
                    if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                        continue
                    for packet in packets:
                        self._queue_world_preview(peer, packet)
                del peer.pending_npc_hits[target]

    def _flush_resists(self, peer, combat):
        # AddStateGroup sends saved seconds privately, with the victim as subject.
        sender = peer.senders[0]
        while peer.pending_resists:
            target, generation, saved = peer.pending_resists[0]
            if generation is not None:
                npc = combat.crystals.get(target)
                if npc is None or npc.generation != generation or target not in peer.preview_visible:
                    peer.pending_resists.popleft()
                    continue
            if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                break
            kind = 52 if generation is None else 53
            self._queue_world_preview(peer, struct.pack("<BBHIB", 0x71, 0x91, target, saved, kind))
            peer.pending_resists.popleft()

    @staticmethod
    def _state_duration(deadline, now):
        # 0x8F carries a signed second count. Permanent states have no
        # deadline and use -1 for both character and NPC recipients.
        return -1 if math.isinf(deadline) else math.ceil(deadline - now)

    def _sync_npc_effects(self, combat, now):
        active = {(target, group, 0): state for target, npc in combat.crystals.items()
                  for group, state in npc.effects.items()}
        for owner in self.online_by_char_name.values():
            pet = owner.soldier
            if pet is not None:
                active.update({(pet.actor, group, 0): state for group, state in pet.effects.items()})
        deferred = None
        tips = {}
        for target, npc in combat.crystals.items():
            for slot, cycle in tuple(npc.cycles.items()):
                if now < cycle.until:
                    key = target, cycle.state.group, slot[1]
                    active[key] = cycle.serial, cycle.until
                    if cycle.state.scaling:
                        # GetStateGroupTipParam uses the adjusted signed HP change.
                        tips[key] = -cycle.amount
                    continue
                # The last tick and the icon expire together. A full send window
                # may defer settlement past the icon's deadline.
                if deferred is None:
                    deferred = {id(hit.periodic) for p in self.online_by_char_name.values()
                                for hit in p.trial_impacts if hit.periodic is not None}
                if id(cycle) not in deferred:
                    del npc.cycles[slot]
        for peer in self.online_by_char_name.values():
            self._flush_resists(peer, combat)
            known = peer.visible_npc_effects
            sender = peer.senders[0]
            for key in sorted(active.keys() | known.keys()):
                target, group, _ = key
                if target not in peer.preview_visible:
                    known.pop(key, None)
                    continue
                previous = known.get(key)
                serial, deadline = active.get(key, (None, now))
                if previous == serial:
                    continue
                needed = int(previous is not None) + int(serial is not None)
                if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
                    continue
                if previous is not None:
                    self._queue_world_preview(peer, encode_sword_state(target, (group, previous), remove=True))
                    del known[key]
                if serial is not None:
                    self._queue_world_preview(peer, encode_sword_state(
                        target, (group, serial), remove=False, duration=self._state_duration(deadline, now), tip=tips.get(key, 0)))
                    known[key] = serial

    @staticmethod
    def _queue_sentry_projectile(combat, npc, fight, action, at, key, pet, aim, critical, auto_id, *, field=None):
        delay = combat.travel_delay(aim, npc, action)
        due = action.impact_time(field.epoch if field else fight.started_at, at, delay)
        source = field or fight
        fight.projectiles.append(SentryProjectile(
            action, due, key, npc.generation, tuple(aim if action.at_target else npc.position),
            source.yaw, source.luck, critical, pet, auto_id))
        fight.projectiles.sort(key=lambda shot: shot.swing_at)

    def _release_sentry_projectile(self, combat, npc, fight, pet, aim):
        auto_id = None
        if pet is None:
            auto_id = (fight.script_target[1] if fight.script_target else
                       self.world_scene.player_auto_ids.get(fight.victim[0]))
        self._queue_sentry_projectile(combat, npc, fight, fight.attack, fight.swing_at, fight.victim, pet,
                                      aim, fight.critical, auto_id)
        fight.clear_stage()

    def _poll_sentry_projectiles(self, combat, actor, npc, fight, online, now):
        # A released unit has its own origin and deadline. A new cast, stun
        # or aggro switch cannot move it or overwrite its critical roll.
        blocked = set()
        pending = []
        for shot in fight.projectiles:
            key = shot.victim
            owner = online.get(key[:2])
            if (shot.generation != npc.generation or owner is None or owner.preview_visible.get(actor) != "npc"
                    or (shot.pet is not None and owner.soldier is not shot.pet)
                    or (shot.player_auto_id is not None
                        and self.world_scene.player_auto_ids.get(key[0]) != shot.player_auto_id)
                    or read_player_attributes(owner.saved_entry_blob).get(7, 0) <= 0):
                continue
            point = self._sentry_target_point(owner, key)
            if point is None:
                continue
            if now + CONTACT_EPSILON < shot.swing_at or key in blocked:
                pending.append(shot)
                continue
            unit = combat.soldiers[shot.pet.summon_key][0] if shot.pet else None
            size = unit.size if unit else combat.character_size(read_player_attributes(owner.saved_entry_blob)[0])
            # Unit columns 10 and 19 can bind the probe to the locked
            # target after creation, independently of its spawn position.
            if not shot.attack.follows_target and math.dist(point[::2], shot.origin[::2]) > shot.attack.radius + size:
                continue
            try:
                if shot.pet:
                    accepted = self._hit_soldier(combat, owner, shot.pet, unit, npc, shot, shot.swing_at)
                else:
                    accepted = self._apply_sentry_hit(combat, npc.sentry, shot, owner, npc)
                if not accepted:
                    blocked.add(key)
                    pending.append(shot)
            except (LookupError, ValueError, OSError):
                self.stats["sentry_projectile_failures"] += 1
        fight.projectiles = pending

    def _sentry_search_task(self, combat, actor, npc, fight, search, at):
        if search.npc_alias:
            # The selected NPC is the callback target, never a player hate key.
            # Keep the player context separate for the following self casts.
            world = self.world_scene
            x, _, z = npc.position
            matches = []
            for handle, obj in world.refresh_objects.items():
                if handle == actor or (obj.get("alias") or "").casefold() != search.npc_alias:
                    continue
                unit = combat.crystals.get(handle)
                if unit is None:
                    continue
                tx, _, tz = unit.position
                if max(abs(int(tx) - int(x)), abs(int(tz) - int(z))) <= search.high:
                    matches.append(unit)
            target = fight.search_npc
            if matches:
                selected = min(matches, key=lambda u: search._position_order(u.position, u.object_id))
                target = selected.object_id, selected.generation
                self._broadcast_npc_action(actor, struct.pack("<BBHH", 0x71, 0x86, actor, target[0]))
            key = fight.victim
            auto_id = key[2] if len(key) == 3 else world.player_auto_ids.get(key[0])
            return SentryTask(at + (1 if matches else 25) * STEP_SECONDS, npc.generation, key, auto_id,
                              search.success if matches else search.fallback, coast=search if matches else None,
                              npc_target=target)

        def visible(target):
            try:
                self.world_scene.straight_ground_move(target.peer, npc.position, target.position)
            except (LookupError, ValueError):
                return False
            return True

        candidates = self._sentry_area_candidates(combat, actor, fight, nearby=bool(search.attribute or search.rank or search.exclude),
                                                  include_pets=bool(search.exclude))
        # The scene witness for an initial self cast is not GetTargetID().
        current = fight.victim if not fight.local_search or fight.victim in fight.targets else None
        if fight.search_npc:
            # The last SetTargetID still points to a friendly NPC. Never
            # redirect an empty enemy search to the player context.
            current = None
        key, action, delay = search.choose(npc.position, candidates, fight.targets, current,
                                           visible, secrets.randbelow, at=at)
        percent = search.threat_percent if delay == 1 else 0
        # Search mode 3 changes the NPC's target immediately, before
        # Coast runs next frame. No retarget for a fallback or ranked hit.
        if (search.first_hated or search.scene_pick == 3) and delay == 1 and key in candidates and key != fight.victim:
            fight.victim = key
            self._broadcast_npc_action(actor, struct.pack("<BBHH", 0x71, 0x86, actor, candidates[key].auto_id))
        if (action is not None or percent) and key in candidates:
            nearby = fight.local_search or search.attribute is not None and (delay == 1 or bool(fight.script_target))
            coast = search if delay == 1 and search.source_state else None
            return SentryTask(at + delay * STEP_SECONDS, npc.generation, key, candidates[key].auto_id,
                              action, nearby, percent, coast=coast)

    def _search_sentry_target(self, combat, actor, npc, fight):
        task = self._sentry_search_task(combat, actor, npc, fight, fight.attack, fight.swing_at)
        chain = fight.script_chain
        fight.clear_attack()
        fight.task = task
        fight.script_chain = chain and task is not None

    @staticmethod
    def _sentry_jump_range(combat, npc, owner, key, point, limit):
        size = (combat.soldiers[owner.soldier.summon_key][0].size if len(key) == 3
                else combat.character_size(read_player_attributes(owner.saved_entry_blob)[0]))
        return method_jump_distance(npc.position, point, npc.size, size) <= limit

    def _finish_sentry_exit(self, combat, npc, fight, owner, now):
        # Consume the exit once, after the last contact has committed. A
        # released projectile has its own lifetime and need not have landed.
        task, within = fight.pending_exit
        if fight.swing_at is not None or now + CONTACT_EPSILON < task.due:
            return
        fight.pending_exit = None
        if task.target != fight.victim or not read_player_attributes(owner.saved_entry_blob).get(7, 0):
            return
        point = self._sentry_target_point(owner, task.target)
        if point is None:
            return
        if within is not None and not self._sentry_jump_range(combat, npc, owner, task.target, point, within):
            return
        fight.task = task

    def _dispatch_sentry_task(self, combat, actor, npc, fight, online, now, *, poll_at=None):
        task = fight.task
        if now + CONTACT_EPSILON < task.due:
            return
        # Coast resolves both AutoIDs again. Never transfer the callback to
        # the next player on the hate list, or to a replacement summon.
        key = task.target
        target = key[2] if len(key) == 3 else self.world_scene.player_auto_ids.get(key[0])
        owner = online.get(key[:2])
        if (npc.generation != task.generation or target != task.auto_id or owner is None
                or owner.preview_visible.get(actor) != "npc" or self._sentry_target_point(owner, key) is None
                or (not task.nearby and key not in fight.targets)):
            fight.clear_attack(stop=True)
            return
        if task.from_exit:
            group, _ = npc.sentry.cooldown(task.action)
            if group and npc.skill_cooldowns.get(group, 0) > now:
                fight.clear_attack(stop=True)
                return
        if task.npc_target:
            handle, generation = task.npc_target
            recipient = combat.crystals.get(handle)
            if recipient is None or recipient.generation != generation:
                fight.clear_attack(stop=True)
                return
            fight.search_npc = task.npc_target
            if task.coast:
                state = task.coast.npc_grant
                # Static timers have no tick or exit callbacks. A delayed
                # search can span the entire lifetime after the expiry pass.
                live = poll_at is None or task.due + state.seconds > poll_at + CONTACT_EPSILON
                if live and not resists_effect(combat, recipient.effects, state.group, task.due):
                    recipient.add_self_state(combat, state, task.due)
                fight.task = task = replace(task, coast=None)
        elif task.coast:
            # Coast resolves both actors before applying either state. Do
            # this once even when several approach polls precede the cast.
            state = task.coast.source_state
            if not resists_effect(combat, npc.effects, state.group, task.due):
                npc.add_self_state(combat, state, task.due)
            group, seconds = task.coast.target_marker
            self._grant_player_effect(owner, combat, group, task.due, seconds)
            fight.task = task = replace(task, coast=None)
        if task.threat_percent:
            # Coast runs once, before SetCurTask. Getting into range can
            # require more polls, even when the callback has already fired.
            # CHateList::Chg with the percentage flag only changes an
            # existing entry. SetCurTask can still aim outside the list.
            if key in fight.targets:
                fight.targets[key] = percentage_hate(fight.targets[key], task.threat_percent)
            if task.action is None:
                fight.task = None
                return  # ChgHate without SetCurTask keeps the current method's recovery.
            fight.task = replace(task, threat_percent=0)
        if task.nearby or isinstance(task.action, AreaAction) and task.action.transfers_destination:
            fight.script_target = key, task.auto_id
        fight.victim = key
        fight.attack = task.action
        fight.ready = task.due
        self._advance_sentry(combat, actor, npc, fight, online[key[:2]], now)

    def _spawn_scene_npc(self, combat, npc, victim, at, spec):
        world = self.world_scene
        if (spec.area not in world.construction.get("area_list_ids", ())
                or combat.crystals.get(npc.object_id) is not npc or not npc.health):
            return
        actor = world.next_player_auto_id
        if actor > 65535 or actor in world.refresh_objects or actor in world.player_auto_ids.values():
            return
        point = self._project_sentry_line(victim, npc.position, secrets.randbelow(360), spec.radius) or npc.position
        template = combat.manager.table(82).row(spec.template).cells
        obj = dict(object_id=actor, kind="npc", template_id=spec.template, npc_name=template[0],
                   appearance_id=int(template[5]), npc_level=spec.sentry.level, portal_yaw=0,
                   position_xz=point[::2], ground_height=point[1], refresh={}, alias=spec.alias,
                   area_id=spec.area, navigation_id=hex(world.preview_navigation_id(point)))
        child = combat.create_target(actor, obj)
        child.start_state_clock(at)
        child.sentry = spec.sentry
        # Npc_Init walks the players in the encounter area, including
        # those absent from the caster's hate list. No owner or lifetime.
        hate = {(p.character_id, p.client_id): spec.initial_hate
                for p in self.online_by_char_name.values()
                if p.in_world and p.saved_entry_blob and read_player_attributes(p.saved_entry_blob).get(7, 0)
                and p.position_xyz and p.character_id in world.player_auto_ids
                and world.death_area(p.position_xyz) == spec.aggro_area}
        combat.crystals[actor] = child
        world.refresh_objects[actor] = obj
        world.next_player_auto_id += 1
        if hate:
            combat.sentry_fights[actor] = SentryFight(targets=hate, ready=at)
        self._trial_sight_pending = True

    def _spawn_sentry_summon(self, combat, npc, fight, at, spec, point, *, observer=None):
        world = self.world_scene
        owner = npc.object_id
        if combat.crystals.get(owner) is not npc or not npc.health or spec.requires_combat and not fight.entered:
            return
        count = sum(1 for child in combat.crystals.values()
                    if child.summon and child.health and child.summon.master == owner
                    and child.summon.category == spec.category and child.summon.active(combat.crystals, at, child))
        if count >= spec.limit and not spec.replace_oldest:
            return
        # Validate the new identity before retiring an existing summon.
        actor = world.next_player_auto_id
        if (not 1 <= actor <= 65535 or actor in world.refresh_objects or actor in combat.crystals
                or actor in world.player_auto_ids.values()):
            raise ValueError("unavailable summon id")
        # Summon_Add rejects a full non-replacing category before GetRandPos.
        # A failed single projection keeps the portal or source coordinates.
        if observer is not None and spec.radius:
            point = self._project_sentry_line(observer, point, secrets.randbelow(360), spec.radius) or point
        template = combat.manager.table(82).row(spec.template).cells
        obj = dict(object_id=actor, kind="npc", template_id=spec.template, npc_name=template[0],
                   appearance_id=int(template[5]), npc_level=spec.sentry.level, portal_yaw=fight.yaw,
                   position_xz=point[::2], ground_height=point[1], refresh={},
                   navigation_id=hex(world.preview_navigation_id(point)))
        if spec.alias:
            obj["alias"] = spec.alias
        if spec.title_format:
            obj["npc_title"] = spec.title_format % world.refresh_objects[owner]["npc_name"]
        spacing = (spec.follow_steps + secrets.randbelow(5)) * .2 if spec.follow_steps else 0.
        child = combat.create_target(actor, obj)
        child.start_state_clock(at)
        child.sentry = spec.sentry
        expires = at + spec.lifetime if spec.lifetime else math.inf
        child.summon = SummonLink(owner, npc.generation, spec.category, expires, spec.death_counter,
                                  spec.max_distance, retire_on_end=spec.requires_combat, follow_distance=spacing)
        # Table 306[4] seeds targets once, not ongoing shared hate (306[17]).
        # ShareHate calls ChgHate(mode=0) once per existing enemy. Each
        # starts at 10, independent of accumulated damage on the master.
        child_fight = SentryFight.for_summon(fight, spec, at)
        # Prepare the replacement completely before removing the old unit.
        if count >= spec.limit:
            self._dismiss_sentry_summons(combat, npc, spec.category, count - spec.limit + 1, 2, at)
        combat.sentry_fights[actor] = child_fight
        combat.crystals[actor] = child
        world.refresh_objects[actor] = obj
        world.next_player_auto_id += 1
        self._trial_sight_pending = True

    def _dismiss_sentry_summons(self, combat, npc, category, amount, reason, at):
        # A delayed dismissal must not act on a replacement master's children.
        if combat.crystals.get(npc.object_id) is not npc:
            return
        # The master's summon list is in creation order. Zero has no limit.
        for actor, child in combat.crystals.items():
            link = child.summon
            if (link and child.health and link.master == npc.object_id and link.category == category
                    and link.active(combat.crystals, at, child)):
                self._retire_sentry_summon(actor, child, at, targets=combat.crystals, reason=reason)
                if amount:
                    amount -= 1
                    if not amount:
                        break

    def _resolve_death_hit(self, combat, source, at):
        for actor in combat.resolve_death_hit(source, at):
            self._publish_npc_recovery(actor, combat.crystals[actor])

    def _retire_sentry_summon(self, actor, npc, at, *, targets=None, reason=2):
        if npc.summon:
            self._kill_sentry_source(actor, npc, at, reason, targets=targets)

    def _kill_sentry_source(self, actor, npc, at, reason, *, targets=None):
        combat = self.world_scene.trial_combat
        if not npc.health or combat.crystals.get(actor) is not npc:
            return
        recipient, drops = None, ()
        if reason == 1 and not npc.summon:
            recipient = self._sentry_reward_recipient(combat, npc, combat.sentry_fights.get(actor))
            if recipient is not None and combat.drop_tables is not None:
                drops = tuple(combat.sentry_drop_packets(actor))
            else:
                npc.rolled_drops = ()
        npc.die(at, recipient.character_id if drops else None, targets=targets, reason=reason)
        if npc.death_due is not None:
            self._resolve_death_hit(combat, npc, at)
        if npc.respawn_seconds and not npc.summon:
            self.world_scene.schedule_respawn(actor, npc, at)
        if reason in (0, 2, 6):
            for peer in self.online_by_char_name.values():
                if peer.preview_visible.get(actor) == "npc":
                    peer.pending_npc_hits.pop(actor, None)
                    peer.pending_npc_exits[actor] = reason
            return
        packets = tuple(npc.death_packets(actor, reason))
        if reason == 1 and npc.death_action:
            action = self._direct_action_packet(actor, npc, npc.death_action)
            if action is not None:
                packets += (action,)
        for peer in self.online_by_char_name.values():
            if peer.preview_visible.get(actor) == "npc":
                peer.pending_npc_hits[actor] = npc.generation, packets + (drops if peer is recipient else ())

    @staticmethod
    def _detach_sentry_units(combat, actor, npc, fight):
        fight.interrupt(stop=True)
        if (fight.fields or fight.projectiles) and not (npc.summon and npc.summon.retire_on_end):
            previous = combat.released_units.get(actor)
            released = previous[1] if previous and previous[0] is npc else SentryFight()
            released.fields.extend(fight.fields)
            released.projectiles.extend(fight.projectiles)
            released.projectiles.sort(key=lambda shot: shot.swing_at)
            combat.released_units[actor] = npc, released
            fight.fields.clear()
            fight.projectiles.clear()

    def _advance_script_chain(self, combat, actor, npc, fight, online, now):
        """Drain a finite chain in event order, without advancing the AI selection clock."""
        while fight.script_chain and npc.health:
            if fight.task:
                due = now if fight.task.waiting_to_cast else fight.task.due
            elif fight.swing_at is not None:
                due = fight.swing_at
            elif fight.pending_exit:
                due = fight.pending_exit[0].due
            else:
                fight.script_chain = False
                break
            if due > now + CONTACT_EPSILON:
                break
            if fight.fields:
                self._poll_sentry_fields(combat, actor, npc, fight, due)
                if fight.field_stalled:
                    return
            if fight.task:
                self._dispatch_sentry_task(combat, actor, npc, fight, online, due, poll_at=now)
                if fight.task:
                    # Coast has fired. Pursuit or control can defer UseSkill,
                    # whose wind-up starts only on the actual release frame.
                    if not fight.task.waiting_to_cast:
                        fight.task = replace(fight.task, waiting_to_cast=True)
                    break
                continue
            owner = online.get(fight.victim[:2])
            if owner is None or not read_player_attributes(owner.saved_entry_blob)[7]:
                self._break_sequence_states(combat, npc, fight, due)
                fight.interrupt(stop=True)
                break
            if fight.swing_at is None:
                self._finish_sentry_exit(combat, npc, fight, owner, due)
                continue
            self._advance_sentry(combat, actor, npc, fight, owner, due)
            if fight.swing_at == due:
                # A rejected send or active control retains the original event.
                return

    def _poll_sentries(self, combat, now, *, only=None, skip=None):
        online = {(p.character_id, p.client_id): p for p in self.online_by_char_name.values()
                  if p.in_world and p.saved_entry_blob and read_player_attributes(p.saved_entry_blob).get(7, 0) > 0}
        pending = tuple((actor, fight) for actor, fight in combat.sentry_fights.items()
                        if (only is None or only.get(actor) is fight) and (not skip or skip.get(actor) is not fight))
        for actor, fight in pending:
            npc = combat.crystals.get(actor)
            if npc is None or not npc.health:
                self._end_grapple(fight, npc)
                if npc is not None:
                    self._detach_sentry_units(combat, actor, npc, fight)
                del combat.sentry_fights[actor]
        # EndFight clears hate and the current task. Independent units
        # still own their original clocks, locks and pending recipients.
        released_units = getattr(combat, "released_units", {}) if only is None else {}
        for actor, (source, released) in tuple(released_units.items()):
            if combat.crystals.get(actor) is source:
                # GetSrcCha can still resolve a corpse until it leaves the
                # scene. Only units registered in column 25 end on death.
                released.field_stalled = False
                self._poll_sentry_units(combat, actor, source, released, online, now, detached=True)
                if released.fields or released.projectiles:
                    continue
            del combat.released_units[actor]
        for actor, fight in pending:
            npc = combat.crystals.get(actor)
            if npc is None or not npc.health or combat.sentry_fights.get(actor) is not fight:
                continue
            if fight.grasp:
                grasp = fight.grasp
                held, group, entry = grasp.target, grasp.group, grasp.entry
                peer, pet = held.peer, held.pet
                active = pet.effects if pet else peer.timed_buffs
                if (online.get((peer.character_id, held.generation)) is not peer
                        or pet is not None and peer.soldier is not pet
                        or active.get(group) is not entry):
                    # AutoIDs can be reused mid-cast. Retire the continuation
                    # as well as the attachment, before enumerating recipients.
                    if active.get(group) is entry:
                        del active[group]
                    fight.grasp = None
                    fight.clear_attack(stop=True)
                elif now + 1e-8 >= grasp.deadline:
                    # The target's own Logic counts down even when the
                    # attacking method is stalled before its 10009 trigger.
                    self._end_grapple(fight, npc)
            if npc.summon:
                if npc.follow_motion:
                    npc.follow_motion = None
                    self._npc_move_packet(actor, 8, npc.position, npc.navigation, .21)
                if not npc.summon.active(combat.crystals, now, npc):
                    self._end_grapple(fight, npc)
                    self._retire_sentry_summon(actor, npc, now)
                    del combat.sentry_fights[actor]
                    continue
                if not fight.entered and not any(actor in p.preview_visible for p in online.values()):
                    continue  # Wait for the create/link packets, including a full sender window.
            fight.field_stalled = False
            if not fight.script_chain:
                self._poll_sentry_units(combat, actor, npc, fight, online, now)
            elif fight.projectiles:
                self._poll_sentry_projectiles(combat, actor, npc, fight, online, now)
            for key in tuple(fight.targets):
                owner = online.get(key[:2])
                point = self._sentry_target_point(owner, key) if owner else None
                if (point is None or owner.preview_visible.get(actor) != "npc"
                        or (npc.training_dummy and combat.horizontal_distance(point, npc) > 2.5)
                        or read_player_attributes(owner.saved_entry_blob).get(7, 0) <= 0):
                    fight.drop_threat_target(key, npc.effects)
            if not fight.targets and not fight.local_search:
                self._end_sentry_fight(combat, actor, npc, now)
                continue
            # A scripted cast can target a nearby player outside the hate list.
            # Do not give that player threat or retarget mid-cast.
            if fight.task is None and fight.script_target:
                key, auto_id = fight.script_target
                owner = online.get(key[:2])
                current = key[2] if len(key) == 3 else self.world_scene.player_auto_ids.get(key[0])
                if (fight.swing_at is None and not fight.pending_exit or owner is None or owner.preview_visible.get(actor) != "npc"
                        or current != auto_id or self._sentry_target_point(owner, key) is None):
                    self._break_sequence_states(combat, npc, fight, now)
                    fight.interrupt(stop=True)
                    if not npc.health:
                        continue
            if not fight.targets and fight.local_search:
                # A self-cast search needs a visible scene context, not inherited threat.
                if fight.task is None and not fight.script_target:
                    if fight.attack is None:
                        continue  # Trigger 14 requires an actual combat target.
                    fight.victim = next((key for key, peer in online.items()
                                         if peer.preview_visible.get(actor) == "npc"), None)
                    if fight.victim is None:
                        continue
            elif (fight.task is None and not fight.script_target and
                  (fight.victim not in fight.targets or fight.swing_at is None and not fight.pending_exit)):
                selected = fight.select_threat_target(npc.effects, now)
                if selected != fight.victim:
                    fight.victim = selected
                    # A fixed sweep already owns its facing and pending hits.
                    # Losing the primary victim must not cancel other recipients.
                    self_cast = ((isinstance(fight.sequence, BranchCast) and fight.sequence.action.self_target)
                                 or (isinstance(fight.sequence, SequenceCast) and fight.sequence.self_target))
                    if fight.area_cast is None and not isinstance(fight.attack, SelfAction) and not self_cast:
                        self._break_sequence_states(combat, npc, fight, now)
                        fight.interrupt(stop=True)
                    target = selected[2] if len(selected) == 3 else self.world_scene.player_auto_ids[selected[0]]
                    self._broadcast_npc_action(actor, struct.pack("<BBHH", 0x71, 0x86, actor, target))
            try:
                if not fight.entered:
                    fight.entered = True
                    if npc.birth_until is not None and now + CONTACT_EPSILON < npc.birth_until:
                        if npc.birth_action.breaks_on_entry:
                            npc.birth_until = now
                        else:
                            fight.ready = max(fight.ready, npc.birth_until)
                    if npc.sentry.opening and (npc.birth_until is None or now + CONTACT_EPSILON >= npc.birth_until):
                        self._open_sentry_fight(combat, actor, npc, fight, online[fight.victim[:2]], now)
                # A slow poll can span both release and impact. Do not retry
                # an already backpressured recipient twice in the same poll.
                deferred = bool(fight.projectiles) and fight.projectiles[0].swing_at <= now + CONTACT_EPSILON
                if fight.script_chain:
                    self._advance_script_chain(combat, actor, npc, fight, online, now)
                    if not npc.health:
                        continue
                else:
                    if fight.task is None:
                        self._advance_sentry(combat, actor, npc, fight, online[fight.victim[:2]], now)
                    if not npc.health:
                        continue
                    if fight.pending_exit:
                        self._finish_sentry_exit(combat, npc, fight, online[fight.victim[:2]], now)
                    if fight.task is not None:
                        self._dispatch_sentry_task(combat, actor, npc, fight, online, now)
                if not deferred and not fight.field_stalled:
                    self._poll_sentry_units(combat, actor, npc, fight, online, now)
            except (LookupError, ValueError, OSError):
                # An unavailable path or failed save must not turn into damage at a distance.
                fight.queued_attacks.clear()
                self._break_sequence_states(combat, npc, fight, now)
                fight.interrupt(stop=True)
                fight.ready = now + STEP_SECONDS

    def _ensure_sentry_fight(self, combat, actor):
        # A first cast along the source's facing starts at the heading the
        # scene sent on spawn. Subsequent hits must preserve any turns.
        fight = combat.sentry_fights.get(actor)
        if fight is None:
            yaw = self.world_scene.refresh_objects.get(actor, {}).get("portal_yaw") or 0
            fight = combat.sentry_fights[actor] = SentryFight(yaw=yaw)
        return fight

    def _sentry_target_point(self, owner, key):
        if len(key) == 2:
            return owner.position_xyz
        pet = owner.soldier
        if not pet or pet.actor != key[2] or not pet.health:
            return None
        obj = self.world_scene.refresh_objects.get(pet.actor)
        if obj is not None:
            x, z = obj["position_xz"]
            return x, obj["ground_height"], z

    @staticmethod
    def _sentry_target_attributes(combat, owner, key, now):
        if key and len(key) == 3:
            pet = owner.soldier
            return pet.health, pet.maximum(combat), pet.effects
        attrs = read_player_attributes(owner.saved_entry_blob)
        maximum = combat._vital_limits(owner.saved_entry_blob, attrs)[0] + health_bonus(combat, owner)
        return attrs[7], maximum, defensive_states(combat, owner, now)

    def _open_sentry_fight(self, combat, actor, npc, fight, owner, now):
        # BeginFight attempts its trigger once. A failed TestUseMethod
        # does not schedule pursuit or retry on the next target change.
        opening = npc.sentry.opening
        if blocks_cast(combat, npc.effects, now) or npc.push_posture or npc.push_motion or (
                now < npc.down_until or now < npc.standing_until):
            return
        if (opening.reach or opening.minimum) and not opening.can_position:
            key = fight.victim
            point = self._sentry_target_point(owner, key)
            if point is None:
                return
            size = (combat.soldiers[owner.soldier.summon_key][0].size if len(key) == 3
                    else combat.character_size(read_player_attributes(owner.saved_entry_blob)[0]))
            if not opening.in_range(combat.horizontal_distance(point, npc), npc.size, size):
                return
        fight.yaw = self.world_scene.refresh_objects.get(actor, {}).get("portal_yaw") or 0
        if opening.action is not None or opening.can_position:
            if fight.task or fight.attack or trait_excludes_skill(combat, npc.effects, opening.skill, now):
                return
            fight.attack = npc.sentry.attempt(
                npc, opening.action or opening, now, secrets.randbelow, combat=combat,
                target=lambda: self._sentry_target_attributes(combat, owner, fight.victim, now))
            fight.entry_task = fight.attack is not None
            return
        self._play_sentry_transition(actor, npc, fight, opening, owner)
        fight.ready = max(fight.ready, now + opening.frames * STEP_SECONDS)
        if opening.marker:
            fight.set_marker(npc, opening.marker, now + opening.seconds)

    def _play_sentry_transition(self, actor, npc, fight, action, owner=None, *, seed=None):
        packet = self._sentry_transition_packet(actor, npc, fight, action, owner, seed=seed)
        if packet is not None:
            self._broadcast_npc_action(actor, packet)

    def _direct_action_packet(self, actor, npc, action, owner=None):
        active = self.world_scene.trial_combat.sentry_fights.get(actor)
        yaw = active.yaw if active else self.world_scene.refresh_objects.get(actor, {}).get("portal_yaw") or 0
        if action.mode == 1:
            # SetDead ends combat before trigger 3. GetTargetID is zero,
            # so DirectUseNPCSkill takes the area branch. Its empty input
            # does not overwrite the NPC's previously cached attack point.
            x, z, nav = npc.attack_area
            if not action.flags & (1 << 14):
                yaw = method_heading(npc.position, (x, 0, z))
            npc.action_seed = secrets.randbits(31)
            return encode_skill_start(actor, action.skill, 0, 0, npc.action_seed, yaw, x, z, nav)
        # DirectUseNPCSkill passes a null area pointer for object targets.
        # TaskLogic instead calls GetAttackAreaPos even for these targets.
        if action.mode == 4:
            if not action.flags & (1 << 14):
                npc.attack_area = npc.position[0], npc.position[2], npc.navigation
            npc.action_seed = secrets.randbits(31)
            return encode_target_skill_start(actor, action.skill, actor, 0, npc.action_seed, yaw)
        return self._sentry_transition_packet(actor, npc, SentryFight(yaw=yaw), action, owner)

    def _sentry_ground_aim(self, owner, npc, fight, distance, target=None):
        # G_GetMaxPoint uses the caster yaw unless given an explicit direction.
        # A zero range or a rejected projection resolves to the caster.
        if distance <= 0:
            return npc.position
        yaw = fight.yaw if target is None else method_heading(npc.position, target)
        return self._project_sentry_line(owner, npc.position, yaw, distance) or npc.position

    def _sentry_transition_packet(self, actor, npc, fight, action, owner, *, seed=None):
        # GetSkillTarget modes 1 / 4 / 7: current enemy, caster, ground.
        # Mode 7 with zero method range resolves to the caster's own point.
        target = actor if action.mode == 4 else 0
        point, navigation = npc.position, npc.navigation
        if action.mode == 1:
            key = fight.victim
            target = key[2] if len(key) == 3 else self.world_scene.player_auto_ids[key[0]]
            point = self._sentry_target_point(owner, key)
            navigation = self.world_scene.preview_navigation_id(point)
            if point[::2] != npc.position[::2] and not action.flags & (1 << 14):
                fight.yaw = method_heading(npc.position, point)
        elif action.mode == 7 and action.distance:
            # GetSkillTarget supplies no aim to G_GetMaxPoint. Project
            # along the NPC's own yaw and fall back to its current point.
            if owner is None:
                owner = next((peer for peer in self.online_by_char_name.values()
                              if peer.preview_visible.get(actor) == "npc"), None)
                if owner is None:
                    return
            point = self._sentry_ground_aim(owner, npc, fight, action.distance)
            if point != npc.position:
                navigation = self.world_scene.preview_navigation_id(point)
        fight.aim = tuple(point)
        npc.attack_area = point[0], point[2], navigation
        npc.action_seed = secrets.randbits(31) if seed is None else seed
        return encode_skill_start(
            actor, action.skill, target, 0, npc.action_seed, fight.yaw, point[0], point[2], navigation)

    def _end_sentry_fight(self, combat, actor, npc, now):
        if self.position_worker is not None:
            witness = next((s for s in self.online_by_char_name.values() if s.rust_position is not None), None)
            if witness is not None:
                try:
                    self.position_worker.fight_hit(witness.character_id, witness.rust_position, actor, npc.generation, False)
                except PositionWorkerError:
                    self.stats["rust_fight_rejections"] += 1
                    return
        fight = combat.sentry_fights[actor]
        self._break_sequence_states(combat, npc, fight, now)
        del combat.sentry_fights[actor]
        self._detach_sentry_units(combat, actor, npc, fight)
        if not npc.health:
            return
        if fight.entered and npc.sentry.returning:
            self._play_sentry_transition(actor, npc, fight, npc.sentry.returning)
        if fight.marker:
            fight.retire_marker(npc)
        self._broadcast_npc_action(actor, struct.pack("<BBHH", 0x71, 0x86, actor, 0))
        self._broadcast_npc_action(actor, encode_fight_status(actor, False))
        if fight.entered and npc.summon and npc.summon.retire_on_end:
            self._retire_sentry_summon(actor, npc, now, reason=2)

    def _ground_visual(self, session, key, effect, point, navigation, yaw):
        # SSTC_EFFECT_CREATE for a world point, not an attachment to an actor.
        # Practice-only display experiment. Combat remains on method events.
        if not getattr(self.world_scene, "practice_sentries", False):
            return
        actor = self.world_scene.player_auto_ids[session.character_id]
        body = struct.pack("<BBHfffQii", 0x71, 0xBB, effect, point[0], 0., point[2], navigation, yaw, 0)
        owner_queued = False
        for peer in self._combat_viewers(session, actor):
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, body)
                owner_queued |= peer is session
        self._training_event("visual", key, 0, effect=effect, x=round(point[0], 3), z=round(point[2], 3),
                             navigation=hex(navigation), owner_queued=owner_queued)

    def _broadcast_npc_action(self, actor, packet):
        for peer in self.online_by_char_name.values():
            sender = peer.senders[0]
            if actor in peer.preview_visible and nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, packet)

    @staticmethod
    def _sentry_speed(combat, npc, now):
        live = live_effects(npc.effects, now)
        fish = sum(combat.fish_states[g][0] for g in live if g in combat.fish_states)
        ongoing = sum(cycle.state.slow for cycle in npc.cycles.values() if cycle.until > now)
        return npc.sentry.speed * movement_factor(combat, live, extra=fish + ongoing)

    def _fear_motion(self, combat, actor, mover, owner, origin, speed, now):
        world = self.world_scene
        motion = mover.motion
        if motion is None:
            point = mover.fear_walk.destination(combat, origin, secrets.randbelow(360))
            end, nav = world.straight_ground_move(owner, origin, point)
            if end[::2] != origin[::2]:
                mover.motion = NpcGroundMotion.start(origin, end, speed, now, actor)
                heading = world_heading(origin, end)
                world.refresh_objects[actor]["portal_yaw"] = heading
                if isinstance(mover, SummonedSoldier):
                    mover.heading = heading
                self._npc_move_packet(actor, 1, end, nav, speed)
            return None
        motion.speed = speed
        point = motion.advance(now, actor)
        if point is None:
            return None
        xyz, nav = world.straight_ground_move(owner, origin, point)
        self._publish_npc_position(actor, xyz, nav)
        if point == motion.destination:
            mover.motion = None
            self._npc_move_packet(actor, 8, xyz, nav, .21)
        return xyz, nav

    def _poll_npc_recovery(self, actor, npc, now):
        # A hit queued before expiry may still break the shield. Wait for
        # that transaction before starting the marker or awarding healing.
        shield = npc.shield
        pending = False
        if shield and shield.remaining and now >= shield.entry[1]:
            pending = any(hit.target == actor and hit.generation == npc.generation
                          and shield.started <= hit.at < shield.entry[1]
                          for peer in self.online_by_char_name.values() for hit in peer.trial_impacts)
        if npc.poll_recovery(now, defer_shield=pending, combat=self.world_scene.trial_combat):
            self._publish_npc_recovery(actor, npc)

    def _publish_npc_recovery(self, actor, npc):
        packet = struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 8, npc.health_ratio(npc.health), 0, 0, 0, 0)
        for peer in self.online_by_char_name.values():
            if peer.preview_visible.get(actor) == "npc":
                peer.pending_npc_hits[actor] = npc.generation, (packet,)

    def _sentry_heal_events(self, combat, npc, fight, at):
        steps = fight.attack.healing_steps
        first = steps[fight.heal_cursor]
        pending = {}
        task = None
        while fight.heal_cursor < len(steps):
            step = steps[fight.heal_cursor]
            if (not isinstance(step, HealStateChange) or step.frame != first.frame
                    or step.exit_from != first.exit_from):
                break
            if step.search:
                task = self._sentry_search_task(combat, npc.object_id, npc, fight, step.search, at)
            else:
                step.apply(combat, npc, at, pending)
            fight.heal_cursor += 1
        for group, entry in pending.items():
            if npc.effects.get(group) is entry:
                del npc.effects[group]
        return task

    def _release_sentry_self(self, combat, actor, npc, fight, now):
        steps = fight.attack.healing_steps
        task = None
        while fight.heal_cursor < len(steps):
            pulse = steps[fight.heal_cursor]
            at = fight.started_at + pulse.frame * STEP_SECONDS
            if now + CONTACT_EPSILON < at:
                fight.swing_at = at
                return
            if isinstance(pulse, HealStateChange):
                task = self._sentry_heal_events(combat, npc, fight, at)
                continue
            active = live_effects(fight.expired_for_heal | npc.effects, at)
            amount = pulse.amount(combat, npc, active, secrets.randbelow(20), at) if pulse.percent else 0
            before = npc.health_ratio(npc.health)
            npc.health = min(npc.max_health, npc.health + amount)
            for slot in pulse.slots:
                slot.apply(combat, npc, at)
            if npc.health_ratio(npc.health) != before:
                self._publish_npc_recovery(actor, npc)
            fight.heal_cursor += 1
        at = fight.swing_at
        for state in fight.attack.states:
            if not resists_effect(combat, npc.effects, state.group, at):
                npc.add_self_state(combat, state, at)
        if fight.pending_exit:
            fight.clear_stage()
        else:
            fight.clear_attack()
            fight.task = task
        if npc.recoveries or npc.shield:
            self._poll_npc_recovery(actor, npc, now)
        # A slow poll may already have passed the entire effect.
        for group, (_, end) in tuple(npc.effects.items()):
            if end <= now and not (npc.shield and group == npc.shield.group):
                del npc.effects[group]

    def _advance_sentry(self, combat, actor, npc, fight, victim, now):
        if npc.push_posture or npc.push_motion or now < npc.down_until or now < npc.standing_until:
            return
        rooted = blocks_motion(combat, npc.effects, now)
        if rooted and fight.motion is not None:
            fight.motion = None
            self._npc_move_packet(actor, 8, npc.position, npc.navigation, .21)
        fear = FearWalk.current(combat, npc.effects, now, fight.fear_walk)
        if fear is not fight.fear_walk:
            if fight.motion:
                fight.motion = None
                self._npc_move_packet(actor, 8, npc.position, npc.navigation, .21)
            fight.fear_walk = fear
        if fear:
            if not rooted and not npc.training_dummy:
                point = self._fear_motion(combat, actor, fight, victim, npc.position, self._sentry_speed(combat, npc, now), now)
                if point:
                    npc.position, npc.navigation = point
            return
        if blocks_cast(combat, npc.effects, now):
            return
        save = victim.saved_entry_blob
        enemy = npc.sentry
        pet = victim.soldier if fight.victim and len(fight.victim) == 3 else None
        aim = self._sentry_target_point(victim, fight.victim) if fight.victim else victim.position_xyz
        if aim is None:
            return
        unit = combat.soldiers[pet.summon_key][0] if pet else None

        def in_reach(reach):
            if pet:
                return combat.horizontal_distance(aim, npc) <= unit.size + npc.size + reach
            return combat.in_ground_range(save, aim, npc, reach)

        def finish_contact():
            if fight.attack.connects(npc.position, aim, fight.yaw, in_reach):
                if pet:
                    if not self._hit_soldier(combat, victim, pet, unit, npc, fight, now):
                        return
                elif not self._apply_sentry_hit(combat, enemy, fight, victim, npc):
                    return
            if fight.pending_exit:
                fight.clear_stage()
            else:
                fight.clear_attack()

        if fight.swing_at is not None:
            if now + CONTACT_EPSILON < fight.swing_at:
                if fight.travel is not None:
                    self._sentry_travel_point(actor, npc, fight, victim, now)
                # The final contact can precede arrival. Retire the stage as
                # soon as both finish, even when polling one frame at a time.
                cast = fight.area_cast
                if not cast or fight.travel is not None or cast.cursor < len(cast.action.events):
                    return
            if isinstance(fight.attack, SelfAction):
                self._release_sentry_self(combat, actor, npc, fight, now)
                return
            if isinstance(fight.attack, ThreatSearch):
                self._search_sentry_target(combat, actor, npc, fight)
                return
            if isinstance(fight.sequence, BranchCast):
                self._advance_sentry_branch(combat, actor, npc, fight, victim, now)
                return
            if fight.sequence is not None:
                self._advance_sentry_sequence(combat, actor, npc, fight, victim, now)
                return
            if fight.area_cast is not None:
                self._advance_sentry_area(combat, actor, npc, fight, victim, now)
                return
            attack = fight.attack
            if isinstance(attack, ProjectileAction):
                self._release_sentry_projectile(combat, npc, fight, pet, aim)
                return
            finish_contact()
            return
        if fight.pending_exit or now + CONTACT_EPSILON < fight.ready:
            return
        def target_attributes():
            return self._sentry_target_attributes(combat, victim, fight.victim, now)

        if fight.attack is None:
            fight.attack = enemy.next_attack(npc, fight.queued_attacks, target_attributes, now,
                                             secrets.randbelow, in_reach, combat=combat)
            if fight.attack is None:
                low, high = enemy.interval
                fight.ready = now + (low + secrets.randbelow(high - low + 1)) * STEP_SECONDS
                return
        attack = fight.attack
        if (trait_excludes_skill(combat, npc.effects, attack.skill, now)
                or not enemy.states_allow(combat, npc, attack.skill, now, target_attributes)):
            fight.clear_attack()
            fight.queued_attacks.clear()
            return
        world = self.world_scene
        self_search = isinstance(attack, (ThreatSearch, AreaAction, SkillSequence, BranchAction)) and attack.self_target
        bounds = NpcCastRange.read(attack, combat.metres_per_yard)
        source = attack.source if isinstance(attack, SkillLink) else attack
        entry = source.entry_method if isinstance(source, SkillSequence) else getattr(source, "method", None)
        ground_mode = entry.target_mode if entry and entry.target_mode in (7, 9) else None
        check_distance = not ground_mode and not self_search and bool(bounds.minimum or bounds.maximum)
        size = 0.0
        if check_distance:
            size = unit.size if pet else combat.character_size(read_player_attributes(save)[0])

        def range_side():
            if not check_distance:
                return 0
            return bounds.side(combat.horizontal_distance(aim, npc), npc.size, size)

        if fight.motion is not None:
            speed = self._sentry_speed(combat, npc, now)
            if fight.motion.speed != speed:
                end = fight.motion.destination
                self._npc_move_packet(actor, fight.motion.mode, end, world.preview_navigation_id(end), speed)
                fight.motion.speed = speed
            point = fight.motion.advance(now, actor)
            if point is None:
                return
            npc.position, npc.navigation = world.straight_ground_move(victim, npc.position, point)
            self._publish_npc_position(actor, npc.position, npc.navigation)
            if point != fight.motion.destination and (fight.motion.mode == 3 or range_side() > 0):
                return
            fight.motion = None
            self._npc_move_packet(actor, 8, npc.position, npc.navigation, .21)
        side = range_side()
        if side:
            if not bounds.can_position:
                fight.clear_attack()
                return
            if npc.training_dummy or rooted:
                if isinstance(attack, NpcAnimation):
                    fight.clear_attack()
                return
            if side < 0:
                # AngleMove projects the full minimum plus both radii.
                mode = 3
                retreat = as_f32(as_f32(bounds.minimum + as_f32(npc.size)) + as_f32(size))
                heading = (world_heading(npc.position, aim) + 180) % 360
                end = self._project_sentry_line(victim, npc.position, heading, retreat)
                if not end or end[::2] == npc.position[::2]:
                    fight.clear_attack()
                    return
                nav = world.preview_navigation_id(end)
            else:
                mode = 1
                reach = as_f32(as_f32(as_f32(bounds.maximum) + as_f32(npc.size)) + as_f32(size))
                path = world.approach_path(victim, npc.position, aim)
                stop = as_f32(as_f32(as_f32(.9) * reach) + as_f32(.001))
                end, nav = world.straight_ground_move(victim, npc.position, trim_ground_path(path, stop))
            speed = self._sentry_speed(combat, npc, now)
            fight.motion = NpcGroundMotion.start(npc.position, end, speed, now, actor, mode=mode)
            self._npc_move_packet(actor, mode, end, nav, speed)
            return
        x, _, z = aim
        # Packet targeting may switch to self or ground without changing the victim lock.
        victim_auto_id = pet.actor if pet else world.player_auto_ids[victim.character_id]
        target = victim_auto_id
        if (isinstance(attack, (SkillSequence, BranchAction, ProjectileAction))
                or isinstance(attack, AreaAction) and attack.launches_fields) and fight.victim is None:
            raise ValueError("method sequence requires a locked target")
        # A selected action can lose stamina during pursuit, or enter via
        # a scheduled task. Recheck at UseSkill before cooldown and release.
        cost = enemy.stamina_cost(npc, attack)
        mana = enemy.mana_cost(npc, attack, now, combat)
        if cost > npc.stamina or mana > npc.mana:
            fight.clear_attack()
            return
        if cost:
            npc.change_stamina(combat, -cost, now)
        if mana and not isinstance(attack, SkillSequence):
            self._deduct_sentry_mana(actor, npc, mana)
        seed = secrets.randbits(31)
        fight.task = None
        fight.started_at = now
        fight.aim = tuple(npc.position if self_search else aim)
        fight.critical = CriticalRoll()
        if not (isinstance(source, SelfAction) and source.healing_steps):
            fight.luck = 100 + secrets.randbelow(20)
        # BeginFight schedules a skill without rolling the ordinary AI
        # interval. Retain that distinction across approach movement.
        interval = 0
        if not fight.entry_task:
            low, high = enemy.interval
            interval = (low + secrets.randbelow(high - low + 1)) * STEP_SECONDS
        fight.entry_task = False
        cd, seconds = enemy.cooldown(attack)
        if cd:
            npc.skill_cooldowns[cd] = now + seconds
        if isinstance(attack, SkillLink):
            duration = source.frames * STEP_SECONDS if isinstance(source, SelfAction) else source.timing.duration
            due = now + duration
            task = SentryTask(due, npc.generation, fight.victim, target, attack.successor,
                              nearby=bool(fight.script_target), from_exit=True)
            fight.pending_exit = task, attack.within
            fight.attack = attack = attack.source
        if isinstance(attack, NpcAnimation):
            self._play_sentry_transition(actor, npc, fight, attack, victim, seed=seed)
            # No Hit, collision, state or fabricated release frame. The
            # method still occupies its full duration before the next task.
            fight.ready = now + max(interval, attack.frames * STEP_SECONDS)
            fight.clear_attack()
            return
        if isinstance(attack, BranchAction):
            contacts = [step.contact for step in attack.steps if step.contact]
            if (self._orders_field_timers(contacts)
                    or any(step.exit_links for step in attack.steps)
                    or any(event.countdown or event.retire_source for stage in contacts for event in stage.events)):
                fight.script_chain = True
            fight.sequence = BranchCast(attack, (fight.victim, victim.client_id), npc.action_seed,
                                        now, fresh_seed=seed, target_id=target)
            fight.ready = now + interval
            self._advance_sentry_branch(combat, actor, npc, fight, victim, now)
            return
        if isinstance(attack, SelfAction):
            # The cast target and the recipient of 20024 are independent.
            npc.action_seed = seed
            if attack.aimed:
                fight.yaw = method_heading(npc.position, aim)
                nav = world.preview_navigation_id(aim)
            else:
                target, (x, _, z), nav = actor, npc.position, npc.navigation
            npc.attack_area = x, z, nav
            self._broadcast_npc_action(actor, encode_skill_start(
                actor, attack.skill, target, attack.slot, seed, fight.yaw, x, z, nav))
            fight.swing_at = now + attack.frame * STEP_SECONDS
            fight.ready = now + max(interval, attack.frames * STEP_SECONDS)
            if not attack.frame:
                self._release_sentry_self(combat, actor, npc, fight, now)
            return
        npc.action_seed = seed
        flags = attack.flags
        if ground_mode:
            # The enemy remains the AI's threat target. The method itself has
            # no destination object and carries one fixed point in the packet.
            distance = int(entry.row[10] or 0) * combat.metres_per_yard
            aim = self._sentry_ground_aim(victim, npc, fight, distance, aim if ground_mode == 9 else None)
            fight.aim = tuple(aim)
            target, (x, _, z) = 0, aim
            nav = npc.navigation if aim == npc.position else world.preview_navigation_id(aim)
            if ground_mode == 9 and aim[::2] != npc.position[::2] and not flags & (1 << 14):
                fight.yaw = method_heading(npc.position, aim)
        elif self_search:
            target, (x, _, z), nav = actor, npc.position, npc.navigation
        else:
            if not flags & (1 << 14):
                fight.yaw = method_heading(npc.position, aim)
            nav = world.preview_navigation_id(aim)
        npc.attack_area = x, z, nav
        self._broadcast_npc_action(actor, encode_skill_start(
            actor, attack.skill, target, attack.slot, seed, fight.yaw, x, z, nav))
        if isinstance(attack, ThreatSearch):
            if attack.npc_alias or any((isinstance(a, AreaAction) and (a.transfers_destination or a.checks_segment))
                                       or (isinstance(a, SkillSequence) and a.orders_timers)
                                       or (isinstance(a, BranchAction) and self._orders_field_timers(
                                           [step.contact for step in a.steps if step.contact]))
                                       for a in (attack.success, attack.fallback)):
                fight.script_chain = True
            fight.swing_at = now + attack.frame * STEP_SECONDS
            fight.ready = now + interval
            if not attack.frame:
                self._search_sentry_target(combat, actor, npc, fight)
            return
        if isinstance(attack, SkillSequence):
            stages = [stage for _, stage in attack.stages]
            if attack.orders_timers or self._orders_field_timers(stages):
                fight.script_chain = True
            fight.sequence = attack.start(now, interval=interval, locked=(fight.victim, victim.client_id))
            for stage in fight.sequence.stages:
                if isinstance(stage, AreaCast):
                    stage.locked_auto_id = victim_auto_id
            fight.ready = fight.sequence.ready_at
            self._advance_sentry_sequence(combat, actor, npc, fight, victim, now)
            return
        if isinstance(attack, AreaAction):
            if attack.checks_segment or any(e.search for e in attack.events):
                fight.script_chain = True
            lock = (fight.victim, victim.client_id) if fight.victim else None
            fight.area_cast = attack.start(now, interval=interval, locked=lock)
            fight.area_cast.locked_auto_id = victim_auto_id
            if attack.travel is not None:
                self._prepare_sentry_travel(actor, npc, fight, victim, aim)
            times = fight.area_cast.times
        else:
            times = attack.timing.start(now, interval=interval)
        fight.swing_at, fight.ready = times.releases[0], times.ready_at

        if fight.swing_at <= now:
            if fight.area_cast:
                self._advance_sentry_area(combat, actor, npc, fight, victim, now)
            elif isinstance(attack, ProjectileAction):
                self._release_sentry_projectile(combat, npc, fight, pet, aim)
            else:
                finish_contact()

    @staticmethod
    def _orders_field_timers(stages):
        # A conditional path may select the periodic field only after
        # several methods. Resolve those selectors on their original frames.
        return (all(isinstance(stage, AreaAction) and stage.launches_fields and not stage.travel for stage in stages)
                and any(e.child and e.child.orders_timers for stage in stages for e in stage.events))

    def _break_sequence_states(self, combat, npc, fight, at):
        self._end_grapple(fight, npc)
        cast = fight.area_cast
        if cast and cast.cursor < len(cast.action.events):
            terminal = cast.action.events[-1]
            if terminal.retire_source and terminal.trigger[1] == "4":
                # BreakMethod calls Vanish, which runs phase 4 even if
                # the last enemy has died. Both the redirect and death
                # must execute on exit. A future fixed redirect is not live.
                redirects = cast.action.method.triggers(10011)
                if len(redirects) == 1 and redirects[0][1] == "4" and redirects[0][4] == "0":
                    self._kill_sentry_source(npc.object_id, npc, at, terminal.death_reason, targets=combat.crystals)
                    return
        if isinstance(fight.attack, SelfAction) and fight.swing_at is not None:
            # At the boundary the old method still owns its pending exit.
            # Once polled, the cursor skips that exit and the next method owns it.
            steps = fight.attack.healing_steps
            for index in range(fight.heal_cursor, len(steps)):
                step = steps[index]
                if not isinstance(step, HealStateChange) or step.exit_from is None:
                    continue
                if (fight.started_at + step.exit_from * STEP_SECONDS <= at
                        <= fight.started_at + step.frame * STEP_SECONDS):
                    fight.heal_cursor = index
                    return self._sentry_heal_events(combat, npc, fight, at)
        # The last probe can precede the end of its method. Select by the
        # method clock, even if the cursor is already waiting on another slot.
        if isinstance(fight.sequence, BranchCast):
            flow = fight.sequence
            if flow.ending and flow.cursor < len(flow.action.steps):
                for rule in flow.action.steps[flow.cursor].exit_dispels:
                    rule.apply(combat, npc.effects)
            return
        if isinstance(fight.sequence, SequenceCast):
            stages = fight.sequence.stages
            # A pending exit belongs to the old method up to the next
            # stage, or through the end frame for the last one.
            cast = next((s for s in stages if isinstance(s, AreaCast) and s.times.cost_at <= at
                         and (at < s.times.ready_at or s is stages[-1])), None)
        if cast:
            for rule in cast.action.on_break:
                rule.apply(combat, npc.effects)
            for event in cast.action.events[cast.cursor:]:
                if event.trigger[1] == "4" and event.trigger[4] == "0":
                    if event.dispel:
                        event.dispel.apply(combat, npc.effects)
                    elif event.state_rank and event.self_state:
                        combat.apply_ranked_state(npc, event.self_state, at, *event.state_rank)

    @staticmethod
    def _change_sentry_threat(fight, key, delta, percentage, *, scene_players=False):
        combat_rules.change_threat(fight.targets, key, delta, percentage, scene_players)

    def _last_collision_threat(self, npc, fight, cast, event, at):
        if cast.last_contact is None:
            return
        key, auto_id = cast.last_contact
        current = key[2] if len(key) == 3 else self.world_scene.player_auto_ids.get(key[0])
        if auto_id != current:
            return
        if any(j.matches(at, npc.effects, {}, False, fight.sequence.seed) for j in event.threat_guards):
            return
        self._change_sentry_threat(fight, key, event.threat_delta, event.threat_percentage,
                                   scene_players=cast.action.method.scene_players)

    def _interrupt_sentry(self, combat, npc, fight, at, *, stop=False):
        task = self._break_sequence_states(combat, npc, fight, at)
        # BreakMethod skips natural-end (3) but Vanish still runs exit (4).
        cast = fight.area_cast
        if cast:
            for event in cast.action.events[cast.cursor:]:
                if event.trigger[1] != "4":
                    continue
                if event.threat_delta is not None:
                    self._last_collision_threat(npc, fight, cast, event, at)
                elif not isinstance(fight.sequence, BranchCast):
                    continue
                elif event.dispel and event.trigger[4] == "0":
                    event.dispel.apply(combat, npc.effects)
                elif event.dismiss:
                    self._dismiss_sentry_summons(combat, npc, *event.dismiss, at)
        fight.interrupt(stop=stop)
        fight.task = task

    def _advance_sentry_branch(self, combat, actor, npc, fight, victim, now):
        flow = fight.sequence
        while flow.cursor < len(flow.action.steps):
            if fight.area_cast is not None:
                self._advance_sentry_area(combat, actor, npc, fight, victim, now)
                if not npc.health or fight.area_cast is not None:
                    return
            if (not flow.action.self_target and (fight.victim != flow.locked[0]
                    or victim.client_id != flow.locked[1] or not read_player_attributes(victim.saved_entry_blob)[7])):
                break
            aim = self._sentry_target_point(victim, fight.victim)
            if aim is None:
                break
            at = fight.swing_at = flow.at
            if now + CONTACT_EPSILON < at:
                return
            pet = victim.soldier if len(fight.victim) == 3 else None
            posture = None if pet else victim.posture
            while posture and posture.until <= at:
                posture = posture.following(STEP_SECONDS)
            target_states = pet.effects if pet else victim.timed_buffs
            offset = flow.elapsed

            def within(yards):
                return self._sentry_jump_range(combat, npc, victim, fight.victim, aim,
                                               yards * combat.metres_per_yard)

            rate = modifier(combat, live_effects(npc.effects, at), 1, 51)
            leaving = flow.action.steps[flow.cursor] if flow.ending else None
            step = flow.transition(npc.effects, target_states, bool(posture and posture.kind == 1),
                                   within=within, lucky_rate=rate)
            successor = leaving.successor if leaving else None
            if leaving and leaving.exit_links:
                # EndTrigger stops at the first successful cross-group
                # jump. Read live source states at exit, after the windup.
                successor = next((child for test, child in leaving.exit_links
                                  if test.matches(at, npc.effects, target_states, False, flow.seed)), None)
            if successor:
                # Test the live state first, then run Vanish even when the
                # condition failed and the original skill keeps going.
                for rule in leaving.exit_dispels:
                    rule.apply(combat, npc.effects)
                if flow.cursor == len(flow.action.steps):
                    # An exit handoff belongs to the same scheduled chain.
                    # Keep dispatch on this frame even when clearing the cast.
                    chain = fight.script_chain
                    fight.clear_attack()
                    fight.script_chain = chain
                    fight.task = SentryTask(at, npc.generation, flow.locked[0], flow.target_id,
                                            successor, from_exit=True)
                    return
            if step is None:
                if flow.elapsed > offset and flow.announced:
                    fight.ready = max(fight.ready, flow.at)
                continue
            fight.ready = max(fight.ready, flow.at)
            if flow.action.self_target:
                aim = npc.position
            elif not int(step.method.row[8] or 0) & (1 << 14):
                fight.yaw = method_heading(npc.position, aim)
            if not flow.announced:
                target = actor if flow.action.self_target else (
                    pet.actor if pet else self.world_scene.player_auto_ids[victim.character_id])
                if flow.action.ground_target:
                    target, aim = 0, fight.aim
                npc.action_seed = flow.seed
                nav = self.world_scene.preview_navigation_id(aim)
                npc.attack_area = aim[0], aim[2], nav
                self._broadcast_npc_action(actor, encode_skill_start(
                    actor, flow.action.skill, target, flow.cursor, flow.seed, fight.yaw,
                    aim[0], aim[2], nav))
                flow.announced = True
            if step.contact:
                fight.attack = step.contact
                fight.area_cast = flow.start_contact(step.contact, offset)
                fight.area_cast.locked_auto_id = flow.target_id
                if step.contact.travel:
                    self._prepare_sentry_travel(actor, npc, fight, victim, aim)
        self._break_sequence_states(combat, npc, fight, now)
        fight.clear_attack()

    def _deduct_sentry_mana(self, actor, npc, cost):
        npc.mana = max(0, npc.mana - cost)
        self._broadcast_npc_action(actor, struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 9,
                                                      npc.mana_ratio(), 0, 0, 0, 0))

    def _advance_sentry_sequence(self, combat, actor, npc, fight, victim, now):
        """Keep one start packet and one target through all natural method transitions."""
        sequence = fight.sequence
        while sequence.cursor < len(sequence.stages):
            cast = sequence.stages[sequence.cursor]
            if fight.area_cast is None:
                # A late poll can create a detached unit and enter the
                # following method in one call. Commit its earlier probes
                # before reading target health and modifiers for that method.
                if sequence.cursor and fight.fields and now + CONTACT_EPSILON >= cast.times.cost_at:
                    if any(effect.due + CONTACT_EPSILON < cast.times.cost_at for effect in fight.fields):
                        if not fight.field_stalled:
                            self._poll_sentry_fields(combat, actor, npc, fight, now, before=cast.times.cost_at)
                        if fight.field_stalled:
                            fight.swing_at = cast.times.cost_at
                            return
                if not sequence.self_target and (fight.victim != sequence.locked[0]
                        or victim.client_id != sequence.locked[1] or not read_player_attributes(victim.saved_entry_blob)[7]):
                    self._break_sequence_states(combat, npc, fight, now)
                    fight.interrupt()
                    return
                aim = self._sentry_target_point(victim, fight.victim)
                if aim is None:
                    self._break_sequence_states(combat, npc, fight, now)
                    fight.interrupt()
                    return
                fight.swing_at = cast.times.cost_at
                if now + CONTACT_EPSILON < fight.swing_at:
                    return
                if fight.attack is not cast.action:
                    cost = npc.sentry.mana_cost(npc, cast.action, fight.swing_at, combat)
                    if cost:
                        self._deduct_sentry_mana(actor, npc, cost)
                if isinstance(cast.action, ProjectileAction):
                    if fight.attack is not cast.action:
                        fight.attack = cast.action
                        if not cast.action.flags & (1 << 14):
                            fight.yaw = method_heading(npc.position, aim)
                    fight.swing_at, = cast.times.releases
                    if now + CONTACT_EPSILON < fight.swing_at:
                        return
                    pet = victim.soldier if len(fight.victim) == 3 else None
                    fight.critical = CriticalRoll()
                    self._release_sentry_projectile(combat, npc, fight, pet, aim)
                    sequence.cursor += 1
                    continue
                fight.attack, fight.area_cast = cast.action, cast
                if cast.action.self_target:
                    aim = npc.position
                elif cast.action.method.target_mode in (7, 9):
                    aim = fight.aim
                elif not cast.action.flags & (1 << 14):
                    fight.yaw = method_heading(npc.position, aim)
                if cast.action.travel is not None:
                    self._prepare_sentry_travel(actor, npc, fight, victim, aim)
            self._advance_sentry_area(combat, actor, npc, fight, victim, now)
            if fight.area_cast is not None:
                return
            sequence.cursor += 1
        fight.clear_attack()

    def _project_sentry_line(self, victim, origin, yaw, distance):
        angle = math.radians(yaw - 270)
        point = (origin[0] + math.cos(angle) * distance, origin[1],
                 origin[2] - math.sin(angle) * distance)
        try:
            projected, _ = self.world_scene.straight_ground_move(victim, origin, point)
        except (LookupError, ValueError):
            return None
        return tuple(projected) if projected is not None else None

    def _sentry_attack_point(self, victim, npc, fight, line, target):
        origin = target if line.anchor else npc.position
        if origin is None:
            return None
        yaw = fight.yaw if origin[::2] == npc.position[::2] else world_heading(npc.position, origin)
        return self._project_sentry_line(victim, origin, line.heading(yaw, npc.action_seed), line.distance)

    def _prepare_sentry_travel(self, actor, npc, fight, victim, aim):
        cast = fight.area_cast
        if cast.action.positioning or any(event.line for event in cast.action.events):
            # Its aim and movement are distinct events. The target can move
            # before the aim frame, but cannot move an already fixed point.
            return
        line = cast.action.line
        destination = tuple(aim)
        if line:
            projected = self._sentry_attack_point(victim, npc, fight, line, aim)
            if projected is not None:
                # A phase-4 line belongs to the preceding method. A new
                # method resolves the live victim again on entry.
                if not line.at_end:
                    destination = tuple(projected)
                if (not line.keep_facing and (not line.at_end or cast.action.flags & (1 << 14))
                        and projected[::2] != npc.position[::2]):
                    fight.yaw = world_heading(npc.position, projected)
        cast.destination = destination
        if not cast.action.travel.frame:
            self._start_sentry_travel(actor, npc, fight, victim, cast.times.cost_at)

    def _start_sentry_travel(self, actor, npc, fight, victim, now):
        aim = fight.area_cast.destination
        travel = fight.attack.travel
        distance = math.hypot(npc.position[0] - aim[0], npc.position[2] - aim[2])
        if distance <= travel.stop:
            return
        world = self.world_scene
        end = trim_ground_path((npc.position, aim), travel.stop) if travel.stop else tuple(aim)
        try:
            destination, nav = world.straight_ground_move(victim, npc.position, end)
        except (LookupError, ValueError):
            # No valid line. The method still probes from the current position.
            return
        if travel.mode == 6:
            self._relocate_trial_target(actor, npc, destination, nav)
            return
        speed = as_f32(travel.speed)
        fight.travel = NpcGroundMotion.start(npc.position, destination, speed, now, actor, skill_movement=True)
        # A late poll may have already advanced the caster by the time
        # these units run. Sample its path at each scheduled probe instead.
        for effect in fight.fields:
            if effect.follow_source and effect.cast.times.cost_at == now:
                effect.source_motion = replace(fight.travel)
        self._npc_move_packet(actor, travel.mode, destination, nav, speed)

    def _sentry_travel_point(self, actor, npc, fight, victim, at):
        if fight.travel is None:
            return npc.position
        point = fight.travel.advance(at, actor)
        if point is not None:
            world = self.world_scene
            npc.position, npc.navigation = world.straight_ground_move(victim, npc.position, point)
            self._publish_npc_position(actor, npc.position, npc.navigation)
            if point == fight.travel.destination:
                fight.travel = None
        return npc.position

    @staticmethod
    def _field_cast(child, at, lock, epoch):
        # Resolve every generation of units against the initial action's
        # frame clock so nested releases do not drift by a poll.
        cast = child.start(at, locked=lock)
        offset = round((at - epoch) / STEP_SECONDS)
        times = tuple(epoch + (offset + round(t / STEP_SECONDS)) * STEP_SECONDS
                      for t in child.timing.releases)
        cast.times = replace(cast.times, releases=times)
        return cast, offset

    def _place_sentry_field(self, npc, fight, at, event, candidates, victim):
        anchor = int(event.trigger[7] or 0)
        key = fight.area_cast.locked[0]
        target = candidates.get(key)
        cast = fight.area_cast
        # Anchor 4 calls GetAttackAreaPos. A saved projection wins, but
        # character-targeted methods sample the lock at creation otherwise.
        if anchor == 4 and cast.destination is not None:
            origin = cast.destination
        elif anchor in (2, 3) or (anchor == 4 and cast.action.method.target_mode in (1, 4, 8)):
            if cast.action.self_target:
                origin = npc.position
            elif target is None or target.generation != cast.locked[1]:
                return
            else:
                origin = target.position
        elif anchor == 4:
            origin = fight.aim
        else:
            origin = npc.position
        unit = event.unit
        attached = int(unit[10] or 0) > 0
        # These NPC casters have no ride seat. Keep the original source
        # for BeHit even when a unit follows the target or another unit.
        parent = cast.action.method.unit_parent(int(unit[19] or 0), npc, key)
        child = event.child
        if event.delivery:
            # GetAttackAreaPos samples the current target unless a previous
            # trigger saved a point. No 10004 refreshes this shot in flight.
            point = fight.area_cast.destination
            if point is None:
                if target is None or target.generation != fight.area_cast.locked[1]:
                    return
                point = target.position
            cast, offset = self._field_cast(child, at, fight.area_cast.locked, fight.started_at)
            shot = event.delivery.start(origin, point, epoch=fight.started_at, frame=offset)
            fight.fields.append(SentryField(cast, npc.generation, tuple(origin), fight.yaw, fight.luck,
                                            False, None, None, shot, epoch=fight.started_at,
                                            script_target=fight.script_target))
            return
        spec = child.flight
        if spec and spec.interval is None:
            destination = cast.destination or fight.aim
            if event.sample_at_launch:
                if target is None or target.generation != cast.locked[1]:
                    return
                destination = target.position
            count = int(event.trigger[6])
            if count == 1:
                self._launch_fixed_field(victim, fight, npc, child, at, origin, destination, fight.yaw)
                return
            # CreateMethodUnit uses integer division, inclusive endpoints
            # and one ground projection per ray. Do not re-aim on a retry.
            spread = int(event.trigger[5])
            # CreateMethodUnit gets distance and yaw from the parent
            # before GetInitPos chooses the launch origin for each ray.
            centre_from = npc.position
            radius = math.dist(centre_from[::2], destination[::2])
            centre = method_heading(centre_from, destination) if radius else fight.yaw
            step = spread // (count - 1)
            end = destination
            for index in range(count):
                yaw = (centre - spread // 2 + index * step) % 360
                # A failed projection leaves the preceding attack point set.
                end = self._project_sentry_line(victim, origin, yaw, radius) or end
                self._launch_fixed_field(victim, fight, npc, child, at, origin, end, yaw)
            return
        follow = key if spec or (attached and parent is key) else None
        if follow and target is None:
            return
        locked_route = spec or (child.pursuit and child.events[0].locked)
        if locked_route and (target is None or target.generation != fight.area_cast.locked[1]):
            return
        pet = target.pet if follow or locked_route else None
        cast, offset = self._field_cast(child, at, fight.area_cast.locked, fight.started_at)
        yaw = fight.yaw
        if any(0 < e.arc < 180 and not e.locked for e in child.events) and not child.line:
            # CreateMethodUnit takes the bearing from the source to its
            # saved attack point before GetInitPos chooses the origin.
            aim = fight.area_cast.destination or (target.position if target else None)
            if aim and math.dist(npc.position[::2], aim[::2]) > .001:
                yaw = method_heading(npc.position, aim)
        if child.line:
            line = child.line
            cast.destination = self._project_sentry_line(victim, origin, yaw, line.distance)
            if cast.destination and not line.keep_facing and cast.destination[::2] != origin[::2]:
                yaw = world_heading(origin, cast.destination)
        flight = spec.start(origin, target.position, epoch=fight.started_at, frame=offset) if spec else None
        pursuit = SkillPursuit(child.pursuit, tuple(origin), fight.started_at, offset) if child.pursuit else None
        # Each stationary ray gets its own hit limits. Following a source
        # updates the origin, never the heading selected at creation.
        follows_source = attached and parent is npc
        count = int(event.trigger[6] or 1) if follows_source and not (spec or pursuit) else 1
        spread = int(event.trigger[5]) if count > 1 else 0
        step = spread // (count - 1) if count > 1 else 0
        for index in range(count):
            if index:
                cast, _ = self._field_cast(child, at, fight.area_cast.locked, fight.started_at)
            heading = (yaw - spread // 2 + index * step) % 360
            fight.fields.append(SentryField(cast, npc.generation, tuple(origin), heading, fight.luck,
                                            follows_source, follow, pet, flight, (), fight.started_at,
                                            pursuit=pursuit, route_auto_id=target.auto_id if locked_route else None,
                                            script_target=fight.script_target))

    def _launch_fixed_field(self, victim, fight, npc, child, at, origin, destination, yaw):
        route = None
        if child.flight.routed:
            try:
                route = self.world_scene.approach_path(victim, origin, destination)
            except (LookupError, ValueError):
                return
            if not route:
                return
        elif child.flight.grounded:
            # A saved attack point may have been projected from another origin.
            # Resolve the actual ground segment from the launch point as well.
            try:
                destination, _ = self.world_scene.straight_ground_move(victim, origin, destination)
            except (LookupError, ValueError):
                return
        field = self._fixed_flight(child, at, origin, destination, yaw, fight.area_cast.locked,
                                   fight.started_at, npc.generation, fight.luck, fight.script_target, route=route)
        if child.flight.end_on_target or any(e.child and e.child.flight for e in child.events):
            key = field.cast.locked[0]
            field.route_auto_id = key[2] if len(key) == 3 else self.world_scene.player_auto_ids.get(key[0])
            field.pet = victim.soldier if len(key) == 3 else None
        fight.fields.append(field)

    def _fixed_flight(self, child, at, origin, destination, yaw, lock, epoch, generation, luck, script_target, *, route=None):
        probe, *terminal = child.events
        checks = tuple(child.flight.checkpoints(origin, destination, int(probe.trigger[3]), terminal=bool(terminal), route=route))
        releases = tuple(frame * STEP_SECONDS for frame, _ in checks)
        points = tuple(point for _, point in checks)
        events = (probe,) * (len(points) - len(terminal)) + tuple(terminal)
        action = replace(child, timing=SkillTiming(releases[-1], releases), events=events)
        cast, _ = self._field_cast(action, at, lock, epoch)
        return SentryField(cast, generation, tuple(origin), yaw, luck, False, None, None, None,
                           points, epoch, script_target=script_target)

    def _relay_sentry_flight(self, npc, effect, child, at, point, targets):
        # EndTrigger(4) launches at the saved endpoint. The new unit runs
        # its own 10010 against the original target at this instant.
        key, generation = effect.cast.locked
        target = targets.get(key)
        if target is not None and target.generation != generation:
            target = None
        origin = target.position if target else point
        bearing = world_heading(point, origin) if math.dist(point[::2], origin[::2]) > .001 else effect.yaw
        yaw = child.line.heading(bearing, npc.action_seed)
        witness = target.peer if target else next((p for p in self.online_by_char_name.values()
                                                   if p.in_world), None)
        end = self._project_sentry_line(witness, origin, yaw, child.line.distance) if witness else None
        # A failed projection leaves the inherited attack point unchanged.
        return self._fixed_flight(child, at, point, end or point, effect.yaw, effect.cast.locked,
                                  effect.epoch, effect.generation, effect.luck, effect.script_target)

    def _pursuit_destination(self, origin, lock, candidates):
        key, generation = lock
        target = candidates.get(key)
        if target is None or target.generation != generation:
            return None
        if origin == target.position:
            return origin
        try:
            point, _ = self.world_scene.straight_ground_move(target.peer, origin, target.position)
            return point
        except (LookupError, ValueError):
            return None

    def _apply_field_limit(self, combat, target, stack, at):
        """Apply an exit state before the unit attempts its separate impact."""
        owner, pet = target.peer, target.pet
        active = pet.effects if pet else owner.timed_buffs
        if not pet:
            sender = owner.senders[0]
            # Reserve the possible HP clamp before drawing resistance or
            # allocating a state serial. The hit has its own retry cursor.
            if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                return False

        def grant(group, seconds):
            if pet:
                return pet.grant_effect(combat, group, at, seconds)
            return self._grant_player_effect(owner, combat, group, at, seconds)

        if stack.apply(combat, active, at, grant):
            if pet:
                pet.health = min(pet.health, pet.maximum(combat))
                self._sync_summon_health(combat, pet)
            else:
                self._reset_limits(owner, combat, live_effects(active, at), stamina_limit=False, health_only=True)
        return True

    def _poll_sentry_units(self, combat, actor, npc, fight, online, now, *, detached=False):
        # Both queues may have been created in one late poll. Process a locked
        # impact before any later field probe, including after source death.
        if fight.fields:
            self._poll_sentry_fields(combat, actor, npc, fight, now, detached=detached, online=online)
        if fight.projectiles and not fight.field_stalled:
            self._poll_sentry_projectiles(combat, actor, npc, fight, online, now)

    def _poll_sentry_fields(self, combat, actor, npc, fight, now, *, before=None, detached=False, online=None):
        # Merge by scheduled frame. Each unit owns its own limits and
        # pending recipients, independent of later actions or movement.
        candidates = script_target = None
        while fight.fields:
            index, due, ready = combat_rules.next_field(fight.fields, now, before, CONTACT_EPSILON)
            effect = fight.fields[index]
            if effect.generation != npc.generation or (not npc.health and effect.attack.vanish_on_death):
                fight.fields.pop(index)
                continue
            if not ready:
                return
            if online is not None and fight.projectiles and fight.projectiles[0].swing_at <= due + CONTACT_EPSILON:
                self._poll_sentry_projectiles(combat, actor, npc, fight, online, due)
                candidates = None  # Earlier damage may have killed or displaced a recipient.
                if fight.projectiles and fight.projectiles[0].swing_at <= due + CONTACT_EPSILON:
                    fight.field_stalled = True  # Retry once next poll, without overtaking this hit.
                    return
            if effect.flight and not effect.follow_target:
                shot = effect.flight
                if shot.advance(shot.destination):
                    effect.origin = effect.last_probe = shot.position
                    effect.flight = None
                    effect.cast, _ = self._field_cast(effect.attack, due, effect.cast.locked, effect.epoch)
                continue
            # Each unit uses its own probe's terrain rule. A redirected
            # child must not inherit the selection sweep's bypass.
            bypass = effect.attack.events[effect.cast.cursor].ignores_terrain
            scan = detached or effect.attack.nearby or bypass
            if candidates is None or script_target != (effect.script_target, scan, bypass):
                script_target = effect.script_target, scan, bypass
                candidates = self._sentry_area_candidates(combat, actor, fight, script_target=effect.script_target,
                                                          nearby=scan, include_pets=scan, ignores_terrain=bypass)
            point = npc.position if effect.follow_source else effect.origin
            if effect.source_motion:
                point = effect.source_motion.advance(due, actor) or effect.origin
                effect.origin = point
                if point == effect.source_motion.destination:
                    effect.source_motion = None
            # A redirect captures the object that was hit. A replacement
            # may enter the area but cannot inherit its route or locked hit.
            route_targets = candidates
            if effect.route_auto_id is not None:
                key = effect.cast.locked[0]
                target = candidates.get(key)
                if target and (target.auto_id != effect.route_auto_id or target.pet is not effect.pet):
                    route_targets = {}
            if effect.pursuit:
                point = effect.pursuit.advance(due, lambda p: self._pursuit_destination(
                    p, effect.cast.locked, route_targets))
                if point[::2] != effect.origin[::2]:
                    effect.yaw = world_heading(effect.origin, point)
                effect.origin = point
                if effect.pursuit.arrived:
                    if effect.attack.events[-1].trigger[1] != "4":
                        # Arrival destroys the unit. Only an explicit end
                        # trigger can strike between periodic probes.
                        fight.fields.pop(index)
                        continue
                    # The final probe uses the original lock and counters.
                    # Keep it detached from the controller during retries.
                    effect.pursuit = None
                    effect.cast.cursor = len(effect.attack.events) - 1
                    releases = effect.cast.times.releases[:-1] + (due,)
                    effect.cast.times = replace(effect.cast.times, releases=releases)
                if due < effect.cast.times.releases[effect.cast.cursor]:
                    continue
            if effect.probe_points:
                point = effect.probe_points[effect.cast.cursor]
            if effect.follow_target:
                parent = route_targets.get(effect.follow_target)
                if parent is None or parent.pet is not effect.pet:
                    fight.fields.pop(index)
                    continue
                if effect.flight:
                    old = effect.flight.position
                    arrived = effect.flight.advance(parent.position)
                    point = effect.flight.position
                    if old[::2] != point[::2]:
                        effect.yaw = world_heading(old, point)
                    if not arrived:
                        continue
                    effect.origin = point
                    effect.flight = None
                    # Arrival freezes the landing point. Later exit events
                    # survive a lethal hit or a blocked recipient on this frame.
                    effect.follow_target = None
                    effect.cast.times = replace(effect.cast.times, releases=(due,) * len(effect.attack.events))
                elif not effect.attack.flight:
                    point = parent.position

            probe = effect.attack.events[effect.cast.cursor]

            def in_range(aim, radius):
                return (effect.attack.method.allows_hostile(player=aim.pet is None)
                        and (probe.segment_length > 0 or math.dist(point[::2], aim.position[::2]) <= radius + aim.size))

            def accept(slot, at, event, lock):
                if event.summon:
                    self._spawn_sentry_summon(combat, npc, fight, at, event.summon, point)
                    return True
                if event.target_stack:
                    key, generation = effect.cast.locked
                    target = route_targets.get(key)
                    if target is None or target.generation != generation:
                        return True
                    return self._apply_field_limit(combat, target, event.target_stack, at)
                if event.unit and event.child:
                    if event.child.flight and event.child.line:
                        fight.fields.append(self._relay_sentry_flight(
                            npc, effect, event.child, at, point, route_targets))
                        return True
                    # G_GetInitPos 0/1 reads the parent unit itself. A
                    # redirected launch (2/3) samples the target again.
                    origin = point
                    if event.trigger[7] in ("2", "3"):
                        key, generation = effect.cast.locked
                        target = candidates.get(key)
                        if target is None or target.generation != generation or not target.health:
                            return True
                        origin = target.position
                    cast, _ = self._field_cast(event.child, at, effect.cast.locked, effect.epoch)
                    fight.fields.append(SentryField(cast, effect.generation, tuple(origin),
                                                    effect.yaw, effect.luck, False, None, None,
                                                    epoch=effect.epoch, script_target=effect.script_target))
                    return True
                if event.on_contact:
                    target = candidates[lock[0]]
                    child = event.on_contact
                    if isinstance(child, ProjectileAction):
                        self._queue_sentry_projectile(combat, npc, fight, child, at, lock[0], target.pet,
                                                      target.position, CriticalRoll(),
                                                      None if target.pet else target.auto_id, field=effect)
                        return True
                    if child.flight and child.flight.grounded:
                        # 10011 mode 2 chooses one endpoint per collision. The
                        # ray can strike other recipients after that lock moves.
                        try:
                            end, _ = self.world_scene.straight_ground_move(target.peer, point, target.position)
                        except (LookupError, ValueError):
                            return True
                        yaw = method_heading(point, end) if point[::2] != end[::2] else effect.yaw
                        fight.fields.append(self._fixed_flight(child, at, point, end, yaw, lock, effect.epoch,
                                                               effect.generation, effect.luck, effect.script_target))
                        return True
                    cast, frame = self._field_cast(child, at, lock, effect.epoch)
                    origin = target.position if event.launch_at_contact else (
                        npc.position if event.launch_from_source else point)
                    flight = follow = pet = pursuit = None
                    if child.pursuit:
                        pursuit = SkillPursuit(child.pursuit, tuple(origin), effect.epoch, frame)
                        pet = target.pet
                    elif child.flight:
                        flight = child.flight.start(origin, target.position, epoch=effect.epoch, frame=frame)
                        follow, pet = lock[0], target.pet
                    fight.fields.append(SentryField(cast, effect.generation, tuple(origin), effect.yaw, effect.luck,
                                                    False, follow, pet, flight, epoch=effect.epoch,
                                                    pursuit=pursuit,
                                                    route_auto_id=target.auto_id if flight or pursuit else None,
                                                    script_target=effect.script_target))
                    return True
                if event.collision_state:
                    # Flag 20 omits BeHit. Mode 2 selects the last collision,
                    # even if a direct strike against it would be immune.
                    recipient = candidates[lock[0]]
                    owner, pet = recipient.peer, recipient.pet
                    if not self._poll_losses(combat, owner, at, pet):
                        return False
                    alive = pet.health and at < pet.expires if pet else owner.revive_at is None
                    if alive:
                        self._apply_hit_states(combat, (event.collision_state,), at, owner, pet)
                    return True
                if effect.committed_hit != (slot, lock):
                    recipient = candidates[lock[0]]
                    if not self._accept_sentry_contact(combat, npc, effect, candidates, slot, at, lock):
                        return False
                    if effect.committed_hit != (slot, lock):
                        return None
                    if event.after_hit and lock[0] in candidates:
                        self._apply_hit_states(combat, (event.after_hit,), at, recipient.peer, recipient.pet)
                if event.contact_loss:
                    # A blocked script delivery retries only the uncommitted loss.
                    # 20012 uses GetDestObjID_Driver, not the latest collision.
                    key, generation = effect.cast.locked
                    target = candidates.get(key)
                    if target and target.generation == generation:
                        if not self._field_contact_loss(combat, npc, event.contact_loss, target, at):
                            return False
                        if not (target.pet.health if target.pet else read_player_attributes(target.peer.saved_entry_blob)[7]):
                            candidates.pop(key, None)
                effect.committed_hit = None
                return True

            try:
                cursor = effect.cast.cursor
                recipients = route_targets if effect.attack.events[cursor].locked else candidates
                stop = None
                if (effect.attack.flight and effect.attack.flight.end_on_target and not effect.finishing
                        and probe.trigger[1] == "1" and effect.cast.locked[0] in route_targets):
                    stop = effect.cast.locked
                prior_hits = effect.cast.counts.get(stop, 0)
                done = effect.cast.advance(due, point, effect.yaw, recipients, accept, in_range=in_range,
                                           single_event=True, count_successes=True, pause_after=stop,
                                           scope_at=self._scope_reader(effect))
                if stop is not None and effect.cast.counts.get(stop, 0) > prior_hits:
                    effect.end_at_contact(point, due)
                    candidates = None
                    continue
                if effect.finishing and effect.cast.cursor != cursor:
                    if effect.suspended_probe is not None:
                        effect.cast, effect.suspended_probe = effect.suspended_probe, None
                        candidates = None
                        continue
                    done = True
                if effect.pursuit and effect.pursuit.spec.end_on_arrival and effect.cast.counts:
                    done = True
                # CNormalUnitS records this point only after dispatching the
                # entire probe. A stalled recipient still uses the old point.
                if effect.cast.cursor != cursor:
                    effect.last_probe = point
                candidates = None  # A hit can change health, position or target availability.
            except (LookupError, ValueError, OSError):
                self.stats["sentry_field_failures"] += 1
                done = True
            if done:
                fight.fields.pop(index)
            elif effect.due == due and effect.cast.cursor == cursor:
                # Backpressure. Keep the same frame, targets and critical roll.
                fight.field_stalled = True
                return

    def _sentry_area_candidates(self, combat, actor, fight, *, nearby=False, script_target=None, include_pets=False,
                                scene_players=False, ignores_terrain=False):
        world = self.world_scene

        def eligible(peer):
            if not (scene_players or ignores_terrain):
                if peer.preview_visible.get(actor) != "npc":
                    return False
            # Visibility may outlive scene membership during leave or session replacement.
            member = world.members.get(peer.character_id)
            return member is not None and member[0] == peer.client_id and peer.character_id in world.player_auto_ids

        peers = {(s.character_id, s.client_id): s for s in self.online_by_char_name.values()
                 if s.in_world and s.saved_entry_blob and eligible(s)}
        candidates = {}
        keys = fight.targets
        if scene_players:
            keys = peers
        elif nearby:
            # A nearby player can satisfy the spatial test without being
            # on the hate list. Ranked searches still select from hate only.
            keys = dict.fromkeys((*peers, *fight.targets))
            if include_pets:
                for key, peer in peers.items():
                    if peer.soldier and peer.soldier.health:
                        keys[(*key, peer.soldier.actor)] = None
        elif script_target:
            key, auto_id = script_target
            current = key[2] if len(key) == 3 else self.world_scene.player_auto_ids.get(key[0])
            if current != auto_id:
                keys = (k for k in fight.targets if k != key)
            elif key not in keys:
                keys = (*keys, key)
        for key in keys:
            peer = peers.get(key[:2])
            if peer is None:
                continue
            point = self._sentry_target_point(peer, key)
            attrs = read_player_attributes(peer.saved_entry_blob)
            if point is None or attrs[7] <= 0:
                continue
            pet = peer.soldier if len(key) == 3 else None
            unit = combat.soldiers[pet.summon_key][0] if pet else None
            size = unit.size if pet else combat.character_size(attrs[0])
            auto_id = pet.actor if pet else self.world_scene.player_auto_ids[peer.character_id]
            generation = auto_id if scene_players else peer.client_id
            candidates[key] = SentryTarget(auto_id, point, size, generation, peer, pet, unit,
                                           pet.health if pet else attrs[7])
        return candidates

    def _grapple_flag(self, target, flag, source=0, begin=0, end=0, scale=0, extra=0):
        packet = struct.pack("<BBHBHHHII", 0x71, 0x85, target.auto_id, flag, source, begin, end, scale, extra)
        if target.pet:
            self._broadcast_npc_action(target.auto_id, packet)
        else:
            for peer in self._combat_viewers(target.peer, target.auto_id):
                sender = peer.senders[0]
                if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                    self._queue_world_preview(peer, packet)

    def _begin_grapple(self, combat, actor, fight, target, grip, at):
        # The contact jump is independent of the attachment. GetStateTrait(29)
        # and IsRide suppress 10008, without suppressing the next trigger.
        flow = fight.sequence
        flow.cursor, flow.ending = grip.destination, False
        owner, pet = target.peer, target.pet
        active = pet.effects if pet else owner.timed_buffs
        defenses = active if pet else defensive_states(combat, owner, at)
        if ((not pet and owner.ride) or resists_posture(combat, defenses, at)
                or grip.group in active):
            return
        if pet:
            applied = pet.apply(combat, grip.group, math.inf)
        else:
            applied = self._grant_player_effect(owner, combat, grip.group, at, math.inf)
        if applied:
            deadline = at + grip.max_frames * STEP_SECONDS if grip.max_frames else math.inf
            fight.grasp = HeldTarget(target, grip.group, active[grip.group], deadline)
            self._grapple_flag(target, 0x1a, actor, grip.begin, grip.end, grip.scale, grip.extra)

    def _end_grapple(self, fight, npc, *, retry=False):
        if not fight.grasp:
            return True
        grasp = fight.grasp
        target, group, entry = grasp.target, grasp.group, grasp.entry
        owner, pet = target.peer, target.pet
        active = pet.effects if pet else owner.timed_buffs
        # Never release a replacement player, summon or a later grab.
        if (active.get(group) is not entry or owner.client_id != target.generation
                or pet and pet is not owner.soldier):
            fight.grasp = None
            return True
        alive = pet.health if pet else owner.saved_entry_blob and read_player_attributes(owner.saved_entry_blob)[7]
        if owner.in_world and alive and npc:
            sender = owner.senders[0]
            if retry and nt.seq_distance(sender.next_sequence, sender.base) + 2 > sender.window:
                return False
            if pet:
                pet.motion = None
                pet.following = False
                self._broadcast_relocation(pet.actor, npc.position, npc.navigation)
            elif owner.rust_position is not None and self.position_worker is not None:
                try:
                    self._commit_ground_position(owner, npc.position)
                except (LookupError, ValueError, OSError):
                    if retry:
                        return False
                else:
                    owner.manual_motion = owner.stopped_leg = None
                    owner.moving = False
                    self._broadcast_trial_move(owner, 6, owner.position_xyz, npc.navigation, 0)
        del active[group]
        fight.grasp = None
        if owner.in_world and alive:
            self._grapple_flag(target, 0x1b)
        return True

    def _accept_sentry_contact(self, combat, npc, fight, candidates, index, at, lock):
        key, _ = lock
        target = candidates[key]
        peer, pet, unit = target.peer, target.pet, target.unit
        if fight.area_roll != (index, lock):
            fight.area_roll = index, lock
            fight.critical = CriticalRoll()
        fight.swing_at = at
        if pet and fight.attack.control:
            return self._apply_sentry_control(combat, npc, fight, peer, pet)
        if pet:
            if not self._hit_soldier(combat, peer, pet, unit, npc, fight, at):
                return False
            if not pet.health:
                candidates.pop(key)
        elif not self._apply_sentry_hit(combat, npc.sentry, fight, peer, npc):
            return False
        elif not read_player_attributes(peer.saved_entry_blob)[7]:
            candidates.pop(key)
        return True

    def _transfer_sentry_destination(self, actor, npc, fight, witness, candidates):
        """Resolve a scheduled 20026 from the method lock, independent of collisions."""
        cast = fight.area_cast
        # A rejected 10010 retains the initial attack point.
        point = cast.destination or fight.aim
        if point is None:
            return True
        recipient = None
        if cast.action.self_target:
            owner, origin = witness, npc.position
        else:
            key, generation = cast.locked
            recipient = candidates.get(key)
            if recipient is None or recipient.generation != generation:
                return True
            owner, origin = recipient.peer, recipient.position
            if not recipient.pet:
                sender = owner.senders[0]
                if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                    return False
        # TestLineTarget runs from the actor being relocated, even when
        # the caster has already projected a valid position on its own line.
        try:
            destination, nav = self.world_scene.straight_ground_move(owner, origin, point)
        except (LookupError, ValueError):
            return True
        if destination is None or not nav:
            return True
        if recipient is None:
            self._relocate_trial_target(actor, npc, destination, nav)
        elif recipient.pet:
            recipient.pet.motion = None
            recipient.pet.following = False
            self._broadcast_relocation(recipient.pet.actor, destination, nav)
        elif self.position_worker is not None and owner.rust_position is not None:
            try:
                self._commit_ground_position(owner, destination)
            except (LookupError, ValueError, OSError) as error:
                if isinstance(error, PositionWorkerError):
                    self.stats["rust_position_rejections"] += 1
                return True
            owner.manual_motion = owner.stopped_leg = None
            owner.moving = False
            self._broadcast_trial_move(owner, 6, owner.position_xyz, nav, 0)
        return True

    # Optional authoritative movement reader. Never infer flight from altitude or knock-up.
    scope_observer = None

    def _scope_reader(self, source):
        observe = self.scope_observer
        if observe is None:
            return None
        return lambda event, due, target: observe(source, event, due, target)

    def _advance_sentry_area(self, combat, actor, npc, fight, victim, now):
        """Use the current participants and the attacker's position at each scheduled check."""
        cast = fight.area_cast
        # CMethodMainS searches the scene for type 1. The terrain flag
        # controls visibility checks separately from threat membership.
        bypass = any(event.ignores_terrain for event in cast.action.events)
        scan = cast.action.nearby or bypass or any(event.spatial_probe for event in cast.action.events)
        candidates = self._sentry_area_candidates(combat, actor, fight, script_target=fight.script_target,
                                                  nearby=scan, include_pets=scan, ignores_terrain=bypass,
                                                  scene_players=cast.action.method.scene_players)

        def in_range(aim, radius):
            if not cast.action.method.allows_hostile(player=aim.pet is None):
                return False
            if cast.action.events[cast.cursor].segment_length:
                return True  # AreaCast already checked the segment and both sizes.
            if cast.action.events[cast.cursor].counter:
                return math.dist(aim.position[::2], npc.position[::2]) <= radius + aim.size
            if aim.pet:
                return combat.horizontal_distance(aim.position, npc) <= aim.size + npc.size + radius
            return combat.in_ground_range(aim.peer.saved_entry_blob, aim.position, npc, radius)

        def accept(index, at, event, lock):
            if event.countdown:
                rule = event.countdown
                for peer in self._area_players(rule.area):
                    self._grant_countdown(combat, peer, rule, at, rule.duration)
                return True
            if event.scene_spawn:
                self._spawn_scene_npc(combat, npc, victim, at, event.scene_spawn)
                return True
            if event.search:
                fight.task = self._sentry_search_task(combat, actor, npc, fight, event.search, at)
                return True
            if event.trigger[2] == "20026":
                return self._transfer_sentry_destination(actor, npc, fight, victim, candidates)
            if event.target_rage:
                key, generation = cast.locked
                recipient = candidates.get(key)
                if recipient is None or recipient.generation != generation or recipient.pet:
                    return True
                return self._change_rage(recipient.peer, event.target_rage)
            if event.projectile:
                key, generation = cast.locked
                recipient = candidates.get(key)
                if recipient is not None and recipient.generation == generation and recipient.health:
                    self._queue_sentry_projectile(combat, npc, fight, event.projectile, at, key, recipient.pet,
                                                  recipient.position, CriticalRoll(),
                                                  None if recipient.pet else recipient.auto_id)
                return True
            if event.counter:
                recipient = candidates[lock[0]]
                defenses = (recipient.pet.effects if recipient.pet else
                            defensive_states(combat, recipient.peer, at))
                if damage_channels(combat, defenses, at) is not None:
                    event.counter.apply(npc)
                child, _ = self._field_cast(event.on_contact, at, lock, fight.started_at)
                fight.fields.append(SentryField(child, npc.generation, tuple(recipient.position), fight.yaw,
                                                fight.luck, False, None, None, epoch=fight.started_at))
                if child.times.releases[0] <= now:
                    self._poll_sentry_fields(combat, actor, npc, fight, now)
                return True
            if event.release_grapple:
                if not self._end_grapple(fight, npc, retry=True):
                    return False
                candidates.clear()
                candidates.update(self._sentry_area_candidates(combat, actor, fight, script_target=fight.script_target))
                return True
            if event.heal_percent or event.heal_amount:
                before = npc.health
                npc.restore_state_hp(combat, at, event.heal_percent or event.heal_amount, bool(event.heal_percent))
                if npc.health != before:
                    self._publish_npc_recovery(actor, npc)
                return True
            if event.dismiss:
                self._dismiss_sentry_summons(combat, npc, *event.dismiss, at)
                return True
            if event.retire_source:
                if fight.travel is not None:
                    self._sentry_travel_point(actor, npc, fight, victim, at)
                self._kill_sentry_source(actor, npc, at, event.death_reason, targets=combat.crystals)
                return True
            if event.dispel and event.trigger[4] == "0":
                event.dispel.apply(combat, npc.effects)
                return True
            if event.summon and cast.action.self_target:
                point = fight.aim if cast.action.method.target_mode == 7 else npc.position
                if event.summon.portal:
                    try:
                        point = self.world_scene.script_portal(event.summon.portal)
                    except (LookupError, ValueError):
                        return True
                    if point is None:
                        return True
                self._spawn_sentry_summon(combat, npc, fight, at, event.summon, point, observer=victim)
                return True
            if event.target_marker or event.target_stack or event.summon or event.dispel:
                key, generation = cast.locked
                recipient = candidates.get(key)
                if recipient is None or recipient.generation != generation:
                    return True
                if event.dispel:
                    effects = recipient.pet.effects if recipient.pet else recipient.peer.timed_buffs
                    event.dispel.apply(combat, effects)
                elif event.target_marker or event.target_stack:
                    def grant(group, seconds):
                        if recipient.pet:
                            return recipient.pet.grant_effect(combat, group, at, seconds)
                        return self._grant_player_effect(recipient.peer, combat, group, at, seconds)

                    if event.target_stack:
                        active = recipient.pet.effects if recipient.pet else recipient.peer.timed_buffs
                        event.target_stack.apply(combat, active, at, grant)
                    else:
                        grant(*event.target_marker)
                else:
                    self._spawn_sentry_summon(combat, npc, fight, at, event.summon, recipient.position)
                return True
            if event.threat_delta is not None:
                self._last_collision_threat(npc, fight, cast, event, at)
                return True
            if event.self_state is not None:
                state = event.self_state
                if event.state_rank:
                    combat.apply_ranked_state(npc, state, at, *event.state_rank)
                    return True
                if not resists_effect(combat, npc.effects, state.group, at):
                    npc.add_self_state(combat, state, at)
                    if npc.recoveries or npc.shield:
                        self._poll_npc_recovery(actor, npc, now)
                return True
            if event.line is not None:
                target = None
                if event.line.anchor == 1 or (event.line.anchor == 2 and cast.action.method.target_mode in (7, 9)):
                    # The attack point belongs to the cast, not the target's current position.
                    target = cast.destination or fight.aim
                elif event.line.anchor == 2 and cast.action.self_target:
                    target = npc.position
                elif event.line.anchor:
                    key = cast.locked[0] if event.line.anchor == 2 and cast.locked else fight.victim
                    recipient = candidates.get(key)
                    if recipient and (event.line.anchor != 2 or not cast.locked or recipient.generation == cast.locked[1]):
                        target = recipient.position
                point = self._sentry_attack_point(victim, npc, fight, event.line, target)
                if point is not None:
                    cast.destination = point
                    if not event.line.keep_facing and point[::2] != npc.position[::2]:
                        fight.yaw = method_heading(npc.position, point)
                return True
            if event.trigger[2] == "10007":
                if cast.destination is None:
                    if cast.action.line and not cast.action.positioning:
                        return True  # A failed projected jump cannot become a charge at the victim.
                    recipient = candidates.get(cast.locked[0])
                    if recipient is None or recipient.generation != cast.locked[1]:
                        return True
                    cast.destination = tuple(recipient.position)
                self._start_sentry_travel(actor, npc, fight, victim, at)
                return True
            if event.unit is not None:
                if event.child is not None:
                    self._place_sentry_field(npc, fight, at, event, candidates, victim)
                return True
            if event.grapple:
                sender = candidates[lock[0]].peer.senders[0]
                if nt.seq_distance(sender.next_sequence, sender.base) + 2 > sender.window:
                    return False
            target = candidates[lock[0]]
            auto_id = target.auto_id
            if not self._accept_sentry_contact(combat, npc, fight, candidates, index, at, lock):
                return False
            if fight.committed_hit == (index, lock):
                cast.last_contact = lock[0], auto_id
                key = lock[0]
                if event.on_contact:
                    child, frame = self._field_cast(event.on_contact, at, lock, fight.started_at)
                    origin = tuple(npc.position)
                    pursuit = SkillPursuit(child.action.pursuit, origin, fight.started_at, frame)
                    fight.fields.append(SentryField(child, npc.generation, origin, fight.yaw, fight.luck,
                                                    False, None, target.pet, epoch=fight.started_at,
                                                    pursuit=pursuit, route_auto_id=auto_id,
                                                    script_target=fight.script_target))
                    # Create runs the new unit's first frame before the next
                    # collision. Keep the parent order but recheck deaths.
                    self._poll_sentry_fields(combat, actor, npc, fight, at)
                    candidates.clear()
                    candidates.update(self._sentry_area_candidates(
                        combat, actor, fight, script_target=fight.script_target,
                        nearby=scan, include_pets=scan, ignores_terrain=bypass))
                if event.dismount and key in candidates and not candidates[key].pet:
                    rider = candidates[key].peer
                    if rider.ride:
                        rider.ride = None
                        rider.trial_repeat = None
                if event.grapple and key in candidates:
                    self._begin_grapple(combat, actor, fight, candidates[key], event.grapple, at)
                if event.contact_defense is not None:
                    npc.add_self_state(combat, event.contact_defense, at)
                if event.contact_threat:
                    self._change_sentry_threat(fight, key, event.contact_threat, event.threat_percentage,
                                               scene_players=cast.action.method.scene_players)
            else:
                return None
            return True

        def pose_at(at):
            return self._sentry_travel_point(actor, npc, fight, victim, at), fight.yaw

        if cast.advance(now + CONTACT_EPSILON, npc.position, fight.yaw, candidates, accept,
                        caster_size=npc.size, in_range=in_range, pose_at=pose_at, count_successes=True,
                        scope_at=self._scope_reader(npc)):
            if not npc.health:
                fight.interrupt(stop=True)
                return
            if fight.travel is not None:
                end = (cast.times.ready_at if fight.sequence else
                       cast.times.cost_at + cast.action.timing.duration)
                self._sentry_travel_point(actor, npc, fight, victim, min(now, end))
                if fight.travel is not None:
                    if now < end:
                        fight.swing_at = end
                        return
                    self._npc_move_packet(actor, 8, npc.position, npc.navigation, .21)
            fight.clear_stage()
        else:
            fight.swing_at = cast.times.releases[cast.cursor]
            if fight.travel is not None and fight.swing_at > now:
                self._sentry_travel_point(actor, npc, fight, victim, now)

    def _sync_summon_health(self, combat, pet):
        ratio = pet.health * 100 // pet.maximum(combat)
        self.world_scene.refresh_objects[pet.actor]["health_ratio"] = ratio
        self._broadcast_npc_action(pet.actor, struct.pack(
            "<BBHBHHHII", 0x71, 0x85, pet.actor, 8, ratio, 0, 0, 0, 0))

    def _damage_soldier(self, combat, owner, pet, damage, kind, now, *, extras=(), limits=False):
        """Keep the health, number and fatal sequence together across retries."""
        total = damage + sum(extras)
        fatal = total >= pet.health
        for peer in self.online_by_char_name.values():
            if pet.actor not in peer.preview_visible or (peer is not owner and not fatal):
                continue
            needed = 2 + len(extras) + int(limits and not fatal)
            if fatal:
                needed += len(Crystal.death_packets(pet.actor)) + (pet.actor in peer.visible_summons)
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
                return False
        pet.health = max(0, pet.health - total)
        self._sync_summon_health(combat, pet)
        for amount in extras:
            self._broadcast_npc_action(pet.actor, struct.pack("<BBHIB", 0x71, 0x91, pet.actor, amount, 5))
        self._broadcast_npc_action(pet.actor, struct.pack("<BBHIB", 0x71, 0x91, pet.actor, damage, kind))
        if fatal:
            pet.loss_timers.clear()
            self._soldier_death(owner, pet, now + 1)
        return True

    @staticmethod
    def _standalone_loss(states, method):
        # With no preceding damage or mark, reserve the entire hit together.
        return (len(states) == 1 and states[0].instant and states[0].instant.health
                and states[0].chance == 100 and not any(method.damage_terms()))

    def _hit_soldier(self, combat, owner, pet, unit, npc, fight, now):
        if pet.loss_timers:
            if not self._poll_losses(combat, owner, fight.swing_at, pet):
                return False
            if not pet.health:
                return True
        if not fight.attack.method.allows_hostile(player=False):
            return True
        defending = live_effects(pet.effects, fight.swing_at)
        attacking = live_effects(npc.effects, fight.swing_at)
        channels = damage_channels(combat, defending, fight.swing_at)
        if channels is None:
            return True
        enemy = npc.sentry
        _, row = combat.summon_profiles[unit.template]
        stats = combat.manager.table(88).row(row).cells
        toughness = primary_stat(combat, defending, 3, int(stats[7] or 0))
        resistance = npc_critical_resist(stats) + 4 * primary_rate_delta(combat, defending, 3, int(stats[7] or 0))
        defense = 2 * toughness + int(stats[14] or 0) + modifier(combat, defending, 0, 15)
        defense = max(0, defense * (10000 + modifier(combat, defending, 1, 15)) // 10000)
        critical = fight.critical
        damage = enemy.hit_damage(combat, fight.attack, fight.luck, defense,
                                  modifier(combat, attacking, 0, 16), incoming_bonus(combat, defending, attacking),
                                  critical, attacking, defending, resistance,
                                  channels=channels, base_resistance=int(stats[15] or 0))
        if damage is None:
            return True
        states = combat.definitions.hit_states(fight.attack.method)
        if self._standalone_loss(states, fight.attack.method):
            state, = states
            states = ()
            if (not resists_effect(combat, defending, state.group, fight.swing_at)
                    and not self._apply_vital_loss(combat, owner, pet, state.instant, fight.swing_at, now)):
                return False
        if damage:
            extras = extra_hits(combat, defending, fight.swing_at, damage)
            if not self._damage_soldier(combat, owner, pet, damage, 6 if critical.landed else 5, now,
                                        extras=extras, limits=any(s.changes_limits for s in states)):
                return False
            if not pet.health:
                # Lethal damage still counts as a committed contact. There
                # is no surviving summon to receive the subsequent states.
                if isinstance(fight, (SentryField, SentryFight)):
                    fight.committed_hit = fight.area_roll
                return True
        if damage:
            for group in tuple(pet.effects):
                if breaks_on_hit(combat, group):
                    del pet.effects[group]
        if states:
            self._apply_hit_states(combat, states, fight.swing_at, owner, pet)
        if isinstance(fight, (SentryField, SentryFight)):
            fight.committed_hit = fight.area_roll
        return True

    def _plan_sentry_posture(self, combat, npc, fight, victim, retained):
        method = fight.attack.method.row
        if method[16] not in ("1", "3", "4", "5") or victim.guard_since is not None:
            return None
        kind, first, second = (int(v or 0) for v in method[16:19])
        if first <= 0:
            return None
        current = victim.posture
        landing = current and current.kind == 5 and kind == 1
        if not landing and resists_posture(combat, retained, fight.swing_at):
            return None
        if current and ((kind in (3, 4)) or (kind == current.kind == 5)
                        or (kind == current.kind == 1 and current.until >= fight.swing_at + first * STEP_SECONDS)):
            return None
        if kind == 5:
            frames = round(combat.flight_duration(first) / STEP_SECONDS)
            return HitPosture.start(kind, first, second, fight.swing_at, STEP_SECONDS, travel_steps=frames), None
        if kind == 1:
            return HitPosture.start(kind, first, second, fight.swing_at, STEP_SECONDS), None
        if victim.rust_position is None or self.position_worker is None:
            return None
        shift = fight.attack.method.target_shift()
        source = fight.last_probe if isinstance(fight, SentryField) else npc.position
        plan = self._plan_target_shift(victim, combat, shift, source, tuple(victim.position_xyz),
                                       fight.yaw, fight.swing_at)
        if not plan:
            return None
        posture, destination, nav = plan
        return posture, (combat.push_speed, destination, nav)

    def _plan_target_shift(self, session, combat, shift, source, origin, yaw, at):
        point = shift.endpoint(source, origin, yaw, combat.metres_per_yard)
        if point == origin:
            return None
        try:
            destination, nav = self.world_scene.straight_ground_move(session, origin, point)
        except (ValueError, LookupError):
            return None
        if tuple(destination) == origin:
            return None
        # GetCurSpeed selects table 23 key 66 before stance and movement modifiers.
        posture = (shift.push_posture(at, STEP_SECONDS, combat.metres_per_yard, combat.push_speed)
                   if shift.mode == "push" else None)
        return posture, tuple(destination), nav

    @staticmethod
    def _posture_packet(actor, posture):
        values = (posture.kind, posture.first, posture.second) if posture else (0, 0, 0)
        return struct.pack("<BBHBii", 0x71, 0x8E, actor, *values)

    def _set_hit_posture(self, player, posture):
        player.posture = posture
        actor = self.world_scene.player_auto_ids[player.character_id]
        packet = self._posture_packet(actor, posture)
        for peer in self._combat_viewers(player, actor):
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, packet)

    def _apply_hit_posture(self, player, actor, plan, at):
        posture, travel = plan
        self._cancel_actions_for_motion(player)
        player.stopped_leg = None
        player.manual_motion = None
        player.moving = False
        self._set_hit_posture(player, posture)
        if travel:
            speed, destination, nav = travel
            player.manual_motion = GroundMotion(tuple(player.position_xyz), destination, speed,
                                                 GroundMotion.update_count(at, actor), skill_movement=True)
            player.moving = True
            self._broadcast_trial_move(player, 8, destination, nav, speed)

    def _area_players(self, area):
        world = self.world_scene
        if area not in world.construction.get("area_list_ids", ()):
            return
        # G_ForEach_AllAreaPlayer uses scene membership, independently
        # of sight, the hate list and the triggering player's position.
        for peer in self.online_by_char_name.values():
            member = world.members.get(peer.character_id)
            if (member and member[0] == peer.client_id and peer.in_world and peer.position_xyz is not None
                    and peer.saved_entry_blob and read_player_attributes(peer.saved_entry_blob).get(7, 0) > 0
                    and world.death_area(peer.position_xyz) == area):
                yield peer

    def _grant_countdown(self, combat, peer, rule, at, seconds):
        if not self._grant_player_effect(peer, combat, rule.group, at, seconds):
            return
        entry = peer.timed_buffs[rule.group]
        # The cycle and the end of the state have separate clocks.
        # An early natural timeout still reapplies column 16, without
        # pulling the full-length pulse forward.
        pulse = rule.pulse if at + rule.pulse.interval <= entry[1] + CONTACT_EPSILON else None
        peer.loss_timers[rule.group] = LossTimer(pulse, entry, entry[1], renewal=rule)

    def _reduce_countdown(self, combat, reduction, at):
        rule = reduction.countdown
        for peer in self._area_players(rule.area):
            active = peer.timed_buffs
            entry = active.get(rule.group)
            if not entry:
                continue
            remaining = reduction.remaining(entry[1], at)
            if remaining is None:
                continue
            if remaining:
                self._grant_countdown(combat, peer, rule, at, remaining)
                continue
            # Explicit deletion has no natural successor. Dispatch the two
            # immediate children in table order through the normal loss path.
            del active[rule.group]
            peer.loss_timers.pop(rule.group, None)
            group = reduction.expiry_group
            if resists_effect(combat, defensive_states(combat, peer, at), group, at):
                continue
            for index, loss in enumerate(reduction.losses):
                peer.loss_timers[group, index] = LossTimer(loss, None, at)
            # A blocked recipient retains only its uncommitted children.
            # Other players and the source's own exit continue normally.
            self._poll_losses(combat, peer, at)

    def _apply_hit_states(self, combat, states, at, owner, pet=None, *, reacted=False):
        """Commit the four BeHit slots in order, after damage and posture."""
        controlled = reset_limits = False
        active = owner.timed_buffs if pet is None else pet.effects

        def grant(group, seconds):
            if pet is None:
                return self._grant_player_effect(owner, combat, group, at, seconds)
            return pet.grant_effect(combat, group, at, seconds)

        for state in states:
            # Mana is already committed with the player hit. Summons have no MP.
            if state.instant and state.instant.mana:
                continue
            if not state.applies(combat.hit_state_draw):
                continue
            if state.reduction:
                # StateGroup_Add calls TryScnPlayer on the hit recipient.
                if not pet and not resists_effect(combat, defensive_states(combat, owner, at), state.group, at):
                    self._reduce_countdown(combat, state.reduction, at)
                continue
            if state.instant:
                defenses = active if pet else defensive_states(combat, owner, at)
                if resists_effect(combat, defenses, state.group, at):
                    continue
                # The strike and earlier slots have committed. A blocked
                # TriggerCycle must never repeat them or reroll this chance.
                if not self._apply_vital_loss(combat, owner, pet, state.instant, at, at):
                    timers = owner.loss_timers if pet is None else pet.loss_timers
                    timers[state.group] = LossTimer(state.instant, None, at)
                continue
            if state.attributes:
                timers = owner.loss_timers if pet is None else pet.loss_timers
                if state.attributes.apply(combat, active, at, grant, timers=timers):
                    controlled |= state.controls
                    reset_limits |= state.changes_limits
            else:
                controlled |= grant(state.group, state.seconds)
        if reset_limits and pet is None:
            # Space for up to three clamped attributes was reserved with
            # the hit. No second damage number is generated by SetAtb.
            self._reset_limits(owner, combat, live_effects(active, at), stamina_limit=True)
        elif reset_limits:
            pet.health = min(pet.health, pet.maximum(combat))
            self._sync_summon_health(combat, pet)
        # A hit reaction already interrupted the victim. A second stop
        # here would erase a push just committed by _apply_hit_posture.
        if not controlled or reacted:
            return
        self._stop_for_control(owner, pet)

    def _stop_for_control(self, owner, pet=None):
        # Send a single stop even when multiple control slots apply.
        if pet is None:
            self._cancel_actions_for_motion(owner)
            owner.stopped_leg = owner.manual_motion = None
            self._sync_ground_stop(owner)
        else:
            pet.release = pet.special = pet.order = None
            if pet.motion:
                obj = self.world_scene.refresh_objects[pet.actor]
                x, z = obj["position_xz"]
                self._npc_move_packet(pet.actor, 8, (x, obj["ground_height"], z),
                                      int(obj["navigation_id"], 16), .21)
            pet.motion = None
            pet.following = False

    def _apply_sentry_control(self, combat, npc, fight, owner, pet=None):
        control = fight.attack.control
        at = fight.swing_at
        sender = owner.senders[0]
        needed = 2 + bool(owner.pending_trial_cast) + bool(owner.item_motion) + bool(owner.social_action)
        if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
            return False

        if isinstance(fight, (SentryField, SentryFight)):
            fight.committed_hit = fight.area_roll
        # The status and the transfer are independent on-hit triggers. In
        # particular, a category immunity must not swallow a valid transfer.
        if pet is not None:
            applied = pet.grant_effect(combat, control.group, at, control.seconds)
            obj = self.world_scene.refresh_objects[pet.actor]
            x, z = obj["position_xz"]
            origin = (x, obj["ground_height"], z)
        else:
            applied = self._grant_player_effect(owner, combat, control.group, at, control.seconds)
            origin = tuple(owner.position_xyz)
        destination = None
        if control.shift:
            try:
                destination, nav = self.world_scene.straight_ground_move(owner, origin, npc.position)
            except (ValueError, LookupError):
                pass
        if pet is not None:
            if applied:
                pet.release = pet.special = pet.order = None
            if destination is not None:
                self._broadcast_relocation(pet.actor, destination, nav)
            elif applied and pet.motion:
                self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
            if applied or destination is not None:
                pet.motion = None
                pet.following = False
            return True

        if destination is not None and self.position_worker is not None and owner.rust_position is not None:
            try:
                self._commit_ground_position(owner, destination)
            except (LookupError, ValueError, OSError) as error:
                if isinstance(error, PositionWorkerError):
                    self.stats["rust_position_rejections"] += 1
                destination = None
        else:
            destination = None
        if applied or destination is not None:
            self._cancel_actions_for_motion(owner)
            owner.stopped_leg = owner.manual_motion = None
            owner.moving = False
            if destination is not None:
                self._broadcast_trial_move(owner, 6, owner.position_xyz, nav, 0)
            else:
                self._sync_ground_stop(owner)
        return True

    def _field_contact_loss(self, combat, npc, rule, target, at):
        owner, pet = target.peer, target.pet
        if not self._poll_losses(combat, owner, at, pet):
            return False
        if pet:
            if not pet.health or at >= pet.expires:
                return True
            group = int(combat.manager.table(82).row(target.unit.template).cells[8] or 0)
            active = pet.effects
        else:
            attrs = read_player_attributes(owner.saved_entry_blob)
            if not attrs[7]:
                return True
            group = attrs.get(21, 0)
            active = defensive_states(combat, owner, at)
        if not rule.applies(combat, npc.sentry.ai_group, group, active, at):
            return True
        return self._apply_vital_loss(combat, owner, pet, rule.loss, at, at)

    def _apply_vital_loss(self, combat, owner, pet, loss, at, now):
        """Immediate and timed losses use the same shield, death and retry path."""
        if pet:
            damage = loss.amounts(pet.maximum(combat), 0, 0)[0]
            if not damage:
                return True
            extras = extra_hits(combat, pet.effects, at, damage)
            return self._damage_soldier(combat, owner, pet, damage, 5, now, extras=extras)
        active = owner.timed_buffs
        defending = live_effects(active, at)
        shield_group = next((g for g in defending if g in combat.shields), None)
        shield = ShieldBalance(owner.shield_remaining) if shield_group is not None else None
        down = owner.posture and owner.posture.kind == 1 and at < owner.posture.until
        extras = []
        result, exhausted = periodic_loss(
            combat, owner.saved_entry_blob, loss, defending, at,
            shield=shield, down=down, extras=extras)
        return self._commit_player_hit(combat, owner, result, at, mana_loss=loss, shield_group=shield_group,
                                       shield=shield, exhausted=exhausted, extras=extras)

    def _poll_losses(self, combat, owner, now, pet=None):
        """Drain in scheduled order. Stop at the first uncommitted contact."""
        active = owner.timed_buffs if pet is None else pet.effects
        timers = owner.loss_timers if pet is None else pet.loss_timers
        while pending := next_loss(timers, active, now):
            group, timer = pending
            at = timer.due
            if pet is not None:
                if at >= pet.expires or not pet.health:
                    timers.clear()
                    break
            elif owner.revive_at is not None or not read_player_attributes(owner.saved_entry_blob).get(7):
                timers.clear()
                break
            if timer.successor:
                # next_loss matched the original instance. Each new stage
                # gets its own serial, resistance check and effective duration.
                del timers[group]
                del active[group]

                def grant(key, seconds):
                    return (pet.grant_effect(combat, key, at, seconds) if pet else
                            self._grant_player_effect(owner, combat, key, at, seconds))

                timer.successor.apply(combat, active, at, grant, timers=timers)
                continue
            if timer.loss and not self._apply_vital_loss(combat, owner, pet, timer.loss, at, now):
                return False
            if pet and not pet.health:
                break
            if timers.get(group) is timer:
                if timer.renewal:
                    del timers[group]
                    del active[group]
                    self._grant_countdown(combat, owner, timer.renewal, at, timer.renewal.duration)
                    continue
                if (timer.expiry or timer.end_control) and at >= timer.entry[1] - 1e-8:
                    # A final pulse sharing the expiry frame must commit
                    # before handing the clock to the next state.
                    marker, seconds = timer.expiry[0] if timer.expiry else timer.end_control
                    del timers[group]
                    del active[group]
                    granted = (pet.grant_effect(combat, marker, at, seconds) if pet else
                               self._grant_player_effect(owner, combat, marker, at, seconds))
                    if granted and timer.expiry:
                        entry = active[marker]
                        timers[marker] = LossTimer(timer.expiry[1], entry, entry[1])
                    elif granted:
                        self._stop_for_control(owner, pet)
                    continue
                if not timer.loss.interval:
                    del timers[group]
                    continue
                # Requeued events run behind earlier insertions with the same deadline.
                timer.schedule(timer.due + timer.loss.interval)
                timers[group] = timers.pop(group)
        return True

    def _apply_sentry_hit(self, combat, enemy, fight, victim, npc=None):
        if victim.loss_timers:
            if not self._poll_losses(combat, victim, fight.swing_at):
                return False
            if victim.revive_at is not None:
                return True
        if 8258 in victim.timed_buffs and fight.swing_at < victim.timed_buffs[8258][1]:
            return True
        if 7002 in victim.timed_buffs and fight.swing_at < victim.timed_buffs[7002][1]:
            return True
        if GOURD_COVER in victim.timed_buffs and fight.swing_at < victim.timed_buffs[GOURD_COVER][1]:
            return True
        if victim.dodge_from <= fight.swing_at < victim.dodge_until:
            return True
        if victim.self_since <= fight.swing_at < victim.self_until and victim.appearance[2] == 3:
            return True
        if not fight.attack.method.allows_hostile(player=True):
            return True
        if getattr(fight.attack, "control", None):
            return self._apply_sentry_control(combat, npc, fight, victim)
        defenses = defensive_states(combat, victim, fight.swing_at)
        channels = damage_channels(combat, defenses, fight.swing_at)
        if channels is None:
            return True
        save = victim.saved_entry_blob
        defending = live_effects(victim.timed_buffs, fight.swing_at)
        attacking = live_effects(npc.effects, fight.swing_at) if npc else {}
        mitigation = -5000 if 12145 in defending else 0
        if getattr(combat, "dash_group", None) in defending:
            mitigation += (10000 + mitigation) * combat.dash_mitigation // 10000
        mitigation = incoming_bonus(combat, defending, attacking, mitigation)
        shield_group = next((g for g, (_, until) in victim.timed_buffs.items()
                             if g in getattr(combat, "shields", {}) and fight.swing_at < until), None)
        # Keep the new balance local until the receiver has room for the hit.
        shield = ShieldBalance(victim.shield_remaining) if shield_group is not None else None
        critical = getattr(fight, "critical", None) or CriticalRoll()
        extras = []
        result = enemy.strike(
            combat, fight.attack, save, victim.pending_trial_cast, fight.swing_at, fight.luck,
            guarding=victim.guard_since is not None and fight.swing_at >= victim.guard_since,
            mitigation=mitigation, attack_delta=modifier(combat, attacking, 0, 16),
            defense_bonus=modifier(combat, defending, 0, 15),
            defense_percent=modifier(combat, defending, 1, 15),
            hp_bonus=health_bonus(combat, victim, defending), states=defending, shield=shield,
            critical=critical, attacker_states=attacking, channels=channels, extras=extras)
        if result is None:
            return True
        accepted = self._commit_player_hit(combat, victim, result, fight.swing_at, fight=fight, npc=npc,
                                           defenses=defenses, critical=critical, shield_group=shield_group,
                                           shield=shield, extras=extras)
        if accepted and isinstance(fight, (SentryField, SentryFight)):
            fight.committed_hit = fight.area_roll
        return accepted

    def _commit_player_hit(self, combat, victim, result, at, *, fight=None, npc=None, defenses=None,
                           critical=None, shield_group=None, shield=None, exhausted=False, extras=(), mana_loss=None):
        """Commit health, fatal protection, death and revival only after reserving the victim's packets."""
        save = victim.saved_entry_blob
        direct = fight is not None
        updated, private, damage, hp, ratio = result
        direct_damage = direct and damage
        standalone = False
        if direct and damage == 0 and hp:
            states = combat.definitions.hit_states(fight.attack.method)
            standalone = self._standalone_loss(states, fight.attack.method)
            if standalone and not resists_effect(combat, defenses, states[0].group, at):
                # A successful state-only contact passed guard. TriggerCycle
                # owns the damage, including absorption, stamina and death.
                active = live_effects(victim.timed_buffs, at)
                down = victim.posture and victim.posture.kind == 1 and at < victim.posture.until
                extras = []
                result, exhausted = periodic_loss(combat, save, states[0].instant, active, at,
                                                   shield=shield, down=down, extras=extras)
                updated, private, damage, hp, ratio = result
        actor = self.world_scene.player_auto_ids[victim.character_id]
        if shield and shield.absorbed:
            private[:0] = [struct.pack("<BBHIB", 0x71, 0x91, actor, value, 15) for value in shield.absorbed]
        fate = not hp and 8259 in victim.timed_buffs and at < victim.timed_buffs[8259][1]
        soul = None
        if fate:
            attrs = read_player_attributes(save)
            maximum = combat._vital_limits(save, attrs)[0] + health_bonus(combat, victim)
            hp = max(1, maximum * combat.fate_health // 100)
            ratio = hp * 100 // maximum
            updated = update_player_attribute(updated, 7, hp)
            index = next(i for i, p in enumerate(private) if p[:4] == bytes((0x71, 0xB6, 7, 0)))
            private[index] = encode_player_attribute(7, hp)
        elif not hp and 1021 in victim.timed_buffs and at < victim.timed_buffs[1021][1]:
            point = tuple(victim.position_xyz)
            soul = RevivalOffer(actor, point, self.world_scene.preview_navigation_id(point), combat.soul_revive)
            private.append(encode_scene_ui(2, (1, actor, 0)))
        states = (combat.definitions.hit_states(fight.attack.method)
                  if direct and hp and damage is not None and not standalone else ())
        public = []
        # A valid zero still reaches posture and state processing below.
        # BeHit skips DealDamage and the damage messages in this case.
        if damage:
            public.append(struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 8, ratio, 0, 0, 0, 0))
            private.extend(struct.pack("<BBHIB", 0x71, 0x91, actor, value, 3) for value in extras)
            ordinary = damage - sum(extras)
            if ordinary:
                private.append(struct.pack("<BBHIB", 0x71, 0x91, actor, ordinary, 4 if critical and critical.landed else 3))
            if not hp:
                area = self.world_scene.death_area(victim.position_xyz)
                updated = set_dead_area(updated, area)
                deaths = read_player_attributes(save).get(34, 0)
                updated = update_player_attribute(updated, 34, deaths + 1)
                public.append(struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 1, 0, 0, 0, 0, 0))
                public.append(struct.pack("<BBHB", 0x71, 0x80, actor, 1))
        if (states and states[0].instant and states[0].instant.mana
                and not resists_effect(combat, defenses, states[0].group, at)):
            mana_loss = states[0].instant
        if mana_loss and mana_loss.mana:
            updated = drain_mana(combat, updated, mana_loss, live_effects(victim.timed_buffs, at), actor, private, public)
        sender = victim.senders[0]
        broken = [g for g in victim.timed_buffs if direct_damage and hp and breaks_on_hit(combat, g)]
        plan = None
        if npc and hp and damage is not None:
            retained = {g: v for g, v in defenses.items() if g not in broken}
            # BeHit handles a forced dismount before testing the reaction.
            if victim.ride is None or victim.ride.dismount_on_hit:
                plan = self._plan_sentry_posture(combat, npc, fight, victim, retained)
        needed = len(private) + len(public) + (1 + bool(plan[1]) if plan else 0)
        if any(state.changes_limits for state in states):
            needed += 3
        if not plan and (exhausted or any(state.controls for state in states)):
            # Do not draw any state chance or resistance before accepting
            # the hit. A full window must leave the whole contact pending.
            needed += 1 + bool(victim.pending_trial_cast) + bool(victim.item_motion) + bool(victim.social_action)
        if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
            return False
        if updated != save:
            self._checkpoint_trial_save(victim, updated)
        if victim.ride and (not hp or (direct and damage is not None and victim.ride.dismount_on_hit)):
            victim.ride = None
            victim.trial_repeat = None
        for group in broken:
            del victim.timed_buffs[group]
        if fate:
            victim.timed_buffs.pop(8259, None)
            cleanse_effects(combat, victim.timed_buffs)
            for effect in combat.fate_after:
                self._grant_player_effect(victim, combat, effect.group, at, effect.duration)
        if shield:
            victim.shield_remaining = shield.remaining
            if shield.broken:
                victim.timed_buffs.pop(shield_group, None)
        for packet in private:
            self._queue_world_preview(victim, packet)
        for packet in public:
            self._broadcast_npc_action(actor, packet)
            self._queue_world_preview(victim, packet)
        if any(p[:4] == b"\x71\xb6\x09\x00" for p in private):
            self._broadcast_rage(victim)
        if plan:
            self._apply_hit_posture(victim, actor, plan, at)
        if hp and exhausted:
            group, duration = (parse_int(combat.manager.table(23).row(i).cells[1]) for i in (43, 44))
            if self._grant_player_effect(victim, combat, group, at, duration):
                self._stop_for_control(victim)
        if direct_damage and hp and victim.timed_buffs:
            self._trigger_longevity(combat, victim, at)
        if states:
            self._apply_hit_states(combat, states, at, victim, reacted=plan is not None)
        if not hp:
            victim.posture = None
            victim.revival_offer = soul
            victim.revive_at = time.monotonic() + self._field_return_delay()
            victim.sword_fields.clear()
            victim.method_units.clear()
            self._remove_orb(victim)
            self._remove_banner(victim)
            victim.timed_buffs.clear()
            victim.loss_timers.clear()
            victim.shield_remaining = victim.next_mana_pulse = 0
            victim.healing_cycles.clear()
            self._cancel_actions_for_motion(victim)
            victim.pending_item_use = None
            victim.manual_motion = None
            victim.moving = False
            victim.loot_target = None
            victim.seal_group = 0
            victim.self_group = 0
            victim.self_since = victim.self_until = 0
            victim.vigour_tick = None
            victim.resonance_tick = None
            victim.dodge_from = victim.dodge_until = 0
            victim.fury_tick = None
            if victim.sword_state is not None:
                victim.sword_state = None
                for peer in self._combat_viewers(victim, actor):
                    peer.pending_sword_states[actor] = None
        return True

    def _field_combat_enabled(self, session):
        return session.scene_id == 80 or (session.scene_id == 133 and
                                          getattr(self.world_scene, "practice_sentries", False))

    def _field_return_delay(self):
        # GetReliveTime adds one second after the ordinary scene countdown.
        return parse_float(self.world_scene.trial_combat.manager.table(23).row(793).cells[1]) + 1

    def _return_from_death(self, session, *, leaving=False, offer=None):
        world = self.world_scene
        save = session.saved_entry_blob
        if (not save or self.position_worker is None or session.rust_position is None
                or world.trial_combat is None):
            return
        area = decode_player_save(save)["safe_fields"].get("dead_area_id")
        if not area or read_player_attributes(save).get(7) != 0:
            return
        actor = world.player_auto_ids[session.character_id]
        try:
            if offer is not None:
                if offer is not session.revival_offer or session.revive_at is None:
                    return
                portal = {"xyz": offer.position, "navigation_id": hex(offer.navigation)}
            else:
                portal = world.revival_position(area)
            updated, changes, hp, mana = revive_at_portal(world.trial_combat, save)
            if offer and offer.health_percent:
                changes[7] = max(1, hp * offer.health_percent // 100)
                updated = update_player_attribute(updated, 7, changes[7])
            xyz = struct.unpack("<3f", struct.pack("<3f", *portal["xyz"]))
            updated = relocate_player_save(updated, scene_id=session.scene_id, gzs_index=session.gzs_index,
                                           position_xyz=xyz)
            packets = [struct.pack("<BBHBfffQf", 0x71, 0x81, actor, 6, *xyz, int(portal["navigation_id"], 16), 0),
                       struct.pack("<BBHB14x", 0x71, 0x85, actor, 13)]
            for index, value in changes.items():
                packets.append(encode_player_attribute(index, value))
                limit = hp if index == 7 else mana if index == 8 else 0
                if limit:
                    packets.append(struct.pack("<BBHBH12x", 0x71, 0x85, actor, index + 1, value * 100 // limit))
            sender = session.senders[0]
            if not leaving and nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                return
            previous = session.rust_position
            moved = self.position_worker.move(session.character_id, previous, xyz)
            try:
                self.control_plane.write_v11_save(str(session.character_id), updated)
            except (ValueError, OSError):
                session.rust_position = self.position_worker.move(session.character_id, moved, previous.xyz)
                raise
        except (ValueError, LookupError, OSError) as error:
            if isinstance(error, PositionWorkerError):
                self.stats["rust_position_rejections"] += 1
            return
        session.rust_position = moved
        session.position_xyz = list(moved.xyz)
        session.saved_entry_blob = updated
        session.revive_at = None
        session.revival_offer = None
        session.recovery_second = None
        world.update_member(session, session.position_xyz)
        if leaving:
            return
        for packet in packets:
            self._queue_world_preview(session, packet)
            if packet[1] != 0xB6:
                self._broadcast_npc_action(actor, packet)
        self._trial_sight_pending = True

    def _create_summon(self, session, unit, point=None):
        world = self.world_scene
        if world.next_player_auto_id > 65535:
            raise ValueError("summon object id exhausted")
        x, y, z = point or session.position_xyz
        navigation = world.preview_navigation_id((x, y, z))
        actor = world.next_player_auto_id
        world.next_player_auto_id += 1
        world.refresh_objects[actor] = dict(
            object_id=actor, kind="npc", npc_name=unit.name, npc_level=unit.level, template_id=unit.template,
            position_xz=(x, z), ground_height=y, navigation_id=hex(navigation), portal_yaw=session.yaw,
            summon_owner=session.character_id, npc_initial_mana_ratio=0)
        self._trial_sight_pending = True
        return actor

    def _remove_banner(self, session):
        if session.banner is not None:
            self.world_scene.refresh_objects.pop(session.banner.actor, None)
            session.banner = None
            self._trial_sight_pending = True

    def _advance_banner(self, session, combat, now):
        banner = session.banner
        spec = combat.banners[banner.key]
        if not banner.started and banner.actor in session.preview_visible:
            obj = self.world_scene.refresh_objects[banner.actor]
            nav = int(obj["navigation_id"], 16)
            self._broadcast_npc_action(banner.actor, encode_skill_start(
                banner.actor, spec.action, 0, 0, banner.action_seed, obj["portal_yaw"],
                banner.position[0], banner.position[2], nav))
            banner.started = True
        while banner.pulse <= min(now, banner.expires):
            at = banner.pulse
            banner.pulse += spec.interval
            if banner.key == 5078:
                seed = banner.action_seed ^ spec.shuffle_trigger if spec.shuffle_trigger is not None else None
                targets = self._skill_targets(session, combat, banner.position, radius=spec.radius,
                                              limit=spec.limit, by_id=True, shuffle_seed=seed)
                for target, generation in targets:
                    session.trial_impacts.append(TrialImpact(
                        at, target, banner.key, generation, 100 + secrets.randbelow(20)))
                continue
            if math.dist(session.position_xyz[::2], banner.position[::2]) > spec.radius:
                continue
            buff = spec.effect
            if at + buff.duration <= now:
                continue
            replace_effect(combat, session.timed_buffs, buff)
            self._grant_player_effect(session, combat, buff.group, at, buff.duration)
            if spec.heal:
                actor = self.world_scene.player_auto_ids[session.character_id]
                result = combat.restore_health(session.saved_entry_blob, spec.heal, hp_bonus=health_bonus(combat, session))
                self._deliver_heal(session, session, actor, result)
            if banner.key == 5030 and session.in_fight:
                roll = secrets.randbelow(100)
                purge = next(rule for threshold, rule in combat.banner_dispels if roll < threshold)
                purge.apply(combat, session.timed_buffs)
        if now >= banner.expires:
            self._remove_banner(session)

    def _direct_heal(self, combat, caster, recipient, target, key, at, roll, *, percent=None, stamina=True):
        states = getattr(combat, "effects_by_group", {})
        active = live_effects(recipient.timed_buffs, at)
        bonus = sum(states[g].direct_healing for g in active if g in states)
        source = active if caster is recipient else live_effects(caster.timed_buffs, at)
        if roll.luck is None:
            roll.luck = 100 + secrets.randbelow(20)
        roll.critical.landed = False
        result = combat.heal(caster.saved_entry_blob, recipient.saved_entry_blob, roll.luck, key,
                             percent=percent, bonus=bonus, states=source, critical=roll.critical,
                             recipient_states=active, restore_stamina=stamina)
        if not self._deliver_heal(caster, recipient, target, result, roll.critical.landed):
            return False
        roll.advance()
        return True

    def _soul_heal(self, session, combat, key, at, roll, percent, stamina=True):
        actor = self.world_scene.player_auto_ids[session.character_id]
        return self._direct_heal(combat, session, session, actor, key, at, roll,
                                 percent=percent, stamina=stamina)

    def _release_soul(self, session, combat, pending, target, now):
        key = pending.skill_id
        skill = combat.skills[key]
        active = stance(combat, session)
        if key == 5044:
            interval, count = combat.chant
            while pending.melee_hits < count and now >= pending.release_at + pending.melee_hits * interval:
                due = pending.release_at + pending.melee_hits * interval
                if not self._soul_heal(session, combat, key, due, pending.heal_roll,
                                       50 if active else 100, not active):
                    return
                pending.melee_hits += 1
            if pending.melee_hits < count:
                return
        elif key == 5043:
            travel = skill.travel_delay(math.dist(session.position_xyz[::2], pending.aim.position[::2]))
            session.method_units.append(SoulHealing(tuple(pending.aim.position), now + travel, 50 if active else 100))
        elif key in (5011, 5017, 5018, 5019):
            delay, interval, count = combat.soul_areas[key]
            travel = combat.travel_delay(session.position_xyz, target, skill) if key == 5011 else 0
            session.method_units.append(GroundPulse(key, tuple(target.position), now + travel + delay, interval, count))
        elif key in (5013, 5014):
            arrival = now + combat.travel_delay(session.position_xyz, target, skill)
            session.method_units.append(CharmFlight(pending.target, target.generation, arrival, pending))
        elif key == 5016:
            if combat.in_ground_range(session.saved_entry_blob, session.position_xyz, target, skill.contact_reach):
                session.trial_impacts.append(TrialImpact(now, pending.target, key, target.generation))
        else:
            peer = target.peer if key == 5079 else session
            if key == 5079 and (8262 in peer.timed_buffs or not combat.in_ground_range(
                    session.saved_entry_blob, session.position_xyz, target, skill.contact_reach)):
                self._interrupt_trial_cast(session)
                return
            effect = combat.soul_effects[key, read_player_skills(session.saved_entry_blob)[key]]
            replace_effect(combat, peer.timed_buffs, effect)
            self._grant_player_effect(peer, combat, effect.group, now, math.inf if effect.duration < 0 else effect.duration)
        pending.end_at = max(now, pending.start_at + skill.repeat_delay)

    def _advance_ground_pulse(self, session, combat, unit, now):
        skill = combat.skills[unit.key]
        while unit.remaining and unit.at <= now:
            targets = self._area_targets(session, combat, unit.point, skill.contact_reach)[:skill.target_limit]
            if unit.key == 5018 and targets:
                unit.remaining = 1
            for target in targets:
                session.trial_impacts.append(TrialImpact(
                    unit.at, target, unit.key, combat.crystals[target].generation, 100 + secrets.randbelow(20)))
            unit.remaining -= 1
            unit.at += unit.interval
        if not unit.remaining:
            session.method_units.remove(unit)

    def _remove_orb(self, session):
        if session.orb is not None:
            self.world_scene.refresh_objects.pop(session.orb.actor, None)
            session.orb = None
            self._trial_sight_pending = True

    def _advance_orb(self, session, combat, now):
        orb = session.orb
        if now >= orb.expires:
            self._remove_orb(session)
            return
        spec = combat.orb
        if not orb.started and orb.actor in session.preview_visible:
            obj = self.world_scene.refresh_objects[orb.actor]
            nav = int(obj["navigation_id"], 16)
            self._broadcast_npc_action(orb.actor, encode_skill_start(
                orb.actor, spec.action, 0, 0, secrets.randbits(31), obj["portal_yaw"], orb.position[0], orb.position[2], nav))
            orb.started = True
        if now < orb.pulse:
            return
        orb.pulse += int((now - orb.pulse) / spec.interval) * spec.interval
        for target in self._area_targets(session, combat, orb.position, spec.radius)[:spec.limit]:
            npc = combat.crystals[target]
            for status in spec.effects:
                session.grant_npc_effect(combat, npc, status.group, orb.pulse, status.duration)
        orb.pulse += spec.interval

    def _summon_soldier(self, session, unit, now, key=SUMMON_SKILL):
        actor = self._create_summon(session, unit)
        if session.soldier is not None:
            self.world_scene.refresh_objects.pop(session.soldier.actor, None)
        combat = self.world_scene.trial_combat
        hp = combat.soldier_health[key]
        kind, fight = combat.summon_profiles[unit.template]
        bar = combat.soldier_bars[fight][1]
        session.soldier_auto[kind] = [i if i in bar else 0 for i in read_soldier_auto(session.saved_entry_blob, kind)]
        # Summon_AddOne chooses the spacing once per summon, in 0.2 m steps.
        spacing = (unit.follow_steps + secrets.randbelow(5)) * .2 if unit.follow_steps else 0.
        session.soldier = SummonedSoldier(actor, now + unit.duration, summon_key=key, heading=session.yaw,
                                           follow_distance=spacing,
                                           base_health=hp, health=hp)
        self._set_timed_buff(session, 31533, session.soldier.expires)
        session.timed_buffs.pop(13137, None)
        if key == 3092:
            self._set_timed_buff(session, 13137, session.soldier.expires)
        self._trial_sight_pending = True

    def _npc_move_packet(self, actor, mode, xyz, navigation, speed, *, method=1):
        if mode == 1:
            obj = self.world_scene.refresh_objects[actor]
            if obj.get("move_method", 0) != method:
                obj["move_method"] = method
                for peer in self.online_by_char_name.values():
                    if peer.preview_visible.get(actor) == "npc":
                        self._send_move_method(peer, actor, method)
        packet = struct.pack("<BBHBfffQf", 0x71, 0x81, actor, mode, *xyz, navigation, speed)
        self._broadcast_npc_action(actor, packet)

    @staticmethod
    def _soldier_identity(combat, pet):
        unit = combat.soldiers[pet.summon_key][0]
        return combat.summon_profiles[unit.template]

    def _soldier_command(self, session, body):
        combat = self.world_scene.trial_combat
        pet = session.soldier
        now = time.monotonic()
        if (not combat or not session.saved_entry_blob or not pet or not pet.health or pet.expires <= now
                or read_player_attributes(session.saved_entry_blob).get(7, 0) <= 0):
            return
        kind, fight = self._soldier_identity(combat, pet)
        _, allowed = combat.soldier_bars[fight]
        command, value = struct.unpack_from("<HH", body, 2)

        def notify(code, first, second=0):
            self._queue_world_preview(session, encode_scene_ui(code, (first, second, 0)))

        if body[:2] == b"\x29\x8d":
            if command > 1 or value and value not in allowed:
                return
            slots = list(session.soldier_auto[kind])
            moved = value and slots[1 - command] == value
            if moved:
                slots[1 - command] = 0
            slots[command] = value
            try:
                updated = update_soldier_auto(session.saved_entry_blob, kind, slots)
                if updated != session.saved_entry_blob:
                    self._checkpoint_trial_save(session, updated)
            except (OSError, ValueError, LookupError):
                notify(0, 0x93)
                return
            session.soldier_auto[kind] = slots
            if moved:
                notify(0xb4, 1 - command)
            notify(0xb4, command, value)
            return
        if pet.order is not None:
            return
        npc = combat.crystals.get(value)
        valid = npc and npc.health > 0 and session.preview_visible.get(value) == "npc"
        if body[:2] == b"\x29\x8e":
            if command > 2:
                return
            if command == 0 and not valid:
                notify(0, 0x94)
                return
            if command == 2:
                pet.fighting = not pet.fighting
                if not pet.fighting:
                    command = 1
            if command != 2:
                pet.fighting = command == 0
                pet.target = (value, npc.generation) if command == 0 else None
                pet.release = pet.special = None
                if pet.motion:
                    obj = self.world_scene.refresh_objects[pet.actor]
                    x, z = obj["position_xz"]
                    self._npc_move_packet(pet.actor, 8, (x, obj["ground_height"], z), int(obj["navigation_id"], 16), .21)
                    pet.motion = None
                    pet.following = False
            notify(0xb6, int(pet.fighting))
            return
        if command not in allowed or pet.special or blocks_cast(combat, pet.effects, now):
            notify(0, 0x93)
            return
        reason = trait_rejection(combat, pet.effects, command, now)
        if reason:
            notify(0, reason)
            return
        spec = combat.soldier_skills[command]
        if not spec.area and not valid:
            notify(0, 0x94)
            return
        if session.soldier_cooldowns.get((kind, spec.cooldown_group), 0) > now:
            notify(0, 0x29)
            return
        obj = self.world_scene.refresh_objects[pet.actor]
        x, z = obj["position_xz"]
        point = x, obj["ground_height"], z
        unit = combat.soldiers[pet.summon_key][0]
        if not spec.area and combat.horizontal_distance(point, npc) > spec.reach + unit.size + npc.size:
            notify(0, 0x8a)
            return
        self._start_soldier_skill(session, combat, pet, obj, point, spec,
                                  None if spec.area else (value, npc.generation), now)

    def _start_soldier_skill(self, session, combat, pet, obj, point, spec, victim, now):
        kind, _ = self._soldier_identity(combat, pet)
        nav = int(obj["navigation_id"], 16)
        if pet.motion:
            self._npc_move_packet(pet.actor, 8, point, nav, .21)
            pet.motion = None
            pet.following = False
        pet.release = None
        target, aim = 0, point
        if victim:
            pet.target = victim
            target = victim[0]
            npc = combat.crystals[target]
            aim, nav = npc.position, npc.navigation
            if point[::2] != tuple(aim[::2]):
                pet.heading = obj["portal_yaw"] = world_heading(point, aim)
        times = SkillTiming(spec.duration, spec.pulses).start(now)
        pet.special = spec, victim, times, 0
        pet.ready = times.ready_at
        session.soldier_cooldowns[kind, spec.cooldown_group] = now + spec.cooldown
        self._broadcast_npc_action(pet.actor, encode_skill_start(
            pet.actor, spec.key, target, 0, secrets.randbits(31), pet.heading, aim[0], aim[2], nav))
        self._queue_world_preview(session, encode_scene_ui(0xb5, (spec.key, 0, 0)))
        self._training_event("soldier_skill", spec.key, target, actor=pet.actor)

    def _advance_soldier_skill(self, session, combat, pet, origin, unit, now):
        spec, victim, times, index = pet.special
        path = combat.line_shots.get((spec.key, False))
        for pulse, release in times.due(now, index):
            if path:
                angle = math.radians(pet.heading - 270)
                session.method_units.append(LineShot(
                    spec.key, tuple(origin), (math.cos(angle), -math.sin(angle)), release,
                    False, path, locked_target=victim, soldier_actor=pet.actor, soldier_unit=unit))
            else:
                targets = self._skill_targets(session, combat, origin, radius=spec.radius, caster_size=unit.size,
                                              yaw=pet.heading, half_angle=spec.arc, limit=spec.limit,
                                              locked=victim, allow_overlap=True)
                for target, generation in targets:
                    session.trial_impacts.append(TrialImpact(
                        release, target, spec.key, generation, 100 + secrets.randbelow(20),
                        soldier_marked=False, soldier_unit=unit, soldier_actor=pet.actor,
                        knockdown=spec.down, launch_height=spec.height))
            index = pulse + 1
        pet.special = (spec, victim, times, index) if now < pet.ready else None

    def _follow_soldier(self, session, combat, pet, unit, obj, origin, now):
        if not pet.follow_distance:
            return
        world = self.world_scene
        owner = tuple(session.position_xyz)
        model = read_player_attributes(session.saved_entry_blob)[0]
        spacing = pet.follow_distance + combat.character_size(model)
        owner_speed = self._ground_speed(session, combat, model, now)
        factor = movement_factor(combat, pet.effects, now)

        def pace(gap):
            near = gap <= spacing + 4.1
            walking = near and session.move_method == 0
            # In the preview the owner advances in five-frame samples. Avoid
            # sprinting to every short sample and stopping between samples.
            match_owner = near and not session.in_fight
            return (owner_speed + (.002 if walking or match_owner else .04)) * factor, int(not walking)

        distance = math.dist(origin[::2], owner[::2])
        if pet.motion is not None:
            # Do not restart the five-tick clock on every player update.
            if pet.motion.update_count(now, pet.actor) <= pet.motion.last_update:
                return
            previous = pet.motion.speed
            pet.motion.speed, _ = pace(distance)
            step = pet.motion.advance(now, pet.actor)
            if distance > spacing + .1 or (distance > spacing and
                    math.dist(pet.motion.destination[::2], owner[::2]) <= spacing + .001):
                point, nav = world.straight_ground_move(session, origin, step)
                obj.update(position_xz=point[::2], ground_height=point[1], navigation_id=hex(nav))
                self._trial_sight_pending = True
                origin = tuple(point)
                distance = math.dist(origin[::2], owner[::2])
                speed, method = pace(distance)
                if (step != pet.motion.destination and distance > spacing
                        and math.dist(pet.motion.destination[::2], owner[::2]) <= spacing + .1
                        and pet.motion.speed == speed and obj.get("move_method", 0) == method):
                    if previous != speed:
                        end = pet.motion.destination
                        self._npc_move_packet(pet.actor, 1, end, world.preview_navigation_id(end), speed, method=method)
                    return
            pet.motion = None
            pet.following = False
            if distance <= spacing + .1:
                self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
        if distance <= spacing + .1:
            return
        path = world.approach_path(session, origin, owner)
        point, nav = world.straight_ground_move(session, origin, trim_ground_path(path, spacing))
        speed, method = pace(distance)
        pet.motion = NpcGroundMotion.start(origin, point, speed, now, pet.actor)
        pet.following = True
        pet.heading = obj["portal_yaw"] = world_heading(origin, point)
        self._npc_move_packet(pet.actor, 1, point, nav, speed, method=method)

    def _move_soldier(self, session, unit, obj, origin, npc, now):
        pet = session.soldier
        world = self.world_scene
        if npc is None:
            point = tuple(session.position_xyz)
            nav = world.preview_navigation_id(point)
            pet.target = pet.motion = pet.release = None
        else:
            speed = unit.run_speed * movement_factor(world.trial_combat, pet.effects, now)
            if pet.motion is None:
                reach = as_f32(as_f32(as_f32(unit.reach) + as_f32(unit.size)) + as_f32(npc.size))
                path = world.approach_path(session, origin, npc.position)
                stop = as_f32(as_f32(as_f32(.9) * reach) + as_f32(.001))
                end, nav = world.straight_ground_move(session, origin, trim_ground_path(path, stop))
                pet.motion = NpcGroundMotion.start(origin, end, speed, now, pet.actor)
                if origin[::2] != tuple(end[::2]):
                    pet.heading = obj["portal_yaw"] = world_heading(origin, end)
                self._npc_move_packet(pet.actor, 1, end, nav, speed)
                return
            if pet.motion.speed != speed:
                end = pet.motion.destination
                self._npc_move_packet(pet.actor, 1, end, world.preview_navigation_id(end), speed)
                pet.motion.speed = speed
            destination = pet.motion.advance(now, pet.actor)
            if destination is None:
                return
            point, nav = world.straight_ground_move(session, origin, destination)
            if destination == pet.motion.destination:
                pet.motion = None
        obj.update(position_xz=(point[0], point[2]), ground_height=point[1], navigation_id=hex(nav))
        self._trial_sight_pending = True
        if pet.motion is None:
            self._npc_move_packet(pet.actor, 8, point, nav, .21)

    def _order_soldier(self, session, combat, pending, now):
        key = pending.skill_id
        pet = session.soldier
        if not can_order(session, key, combat, now) or pet.actor != pending.soldier_actor:
            self._interrupt_trial_cast(session)
            return
        spec = combat.soldier_orders[key]
        obj = self.world_scene.refresh_objects[pet.actor]
        x, z = obj["position_xz"]
        origin = (x, obj["ground_height"], z)
        nav = int(obj["navigation_id"], 16)
        aim = origin
        victim = 0
        if key == KING_STRIKE:
            victim = pending.target
            npc = combat.crystals[victim]
            aim, nav = npc.position, npc.navigation
            pet.target = victim, npc.generation
            pet.grant_effect(combat, 13136, now, spec.delay)
        if pet.motion is not None:
            self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
        pet.motion = pet.release = None
        pet.following = False
        pet.special = None
        pet.order = key, now, victim, pending.generation
        pet.moved = False
        pet.ready = now + spec.duration
        if victim and origin[::2] != tuple(aim[::2]):
            pet.heading = obj["portal_yaw"] = world_heading(origin, aim)
        self._broadcast_npc_action(pet.actor, encode_skill_start(
            pet.actor, spec.action, victim, 0, secrets.randbits(31), pet.heading, aim[0], aim[2], nav))
        pending.end_at = pending.start_at + combat.skills[key].repeat_delay

    def _advance_soldier_order(self, session, combat, pet, obj, origin, now):
        key, start, victim, generation = pet.order
        spec = combat.soldier_orders[key]
        npc = combat.crystals.get(victim)
        if key == KING_STRIKE:
            if (npc is None or not npc.health or npc.generation != generation
                    or session.preview_visible.get(victim) != "npc"):
                pet.order = pet.target = None
                pet.effects.pop(13136, None)
                return
            delay, offset = combat.king_move
            if not pet.moved and now >= start + delay:
                x, y, z = npc.position
                distance = math.dist(origin[::2], npc.position[::2])
                scale = offset / distance if distance else 0
                point = (x + (origin[0] - x) * scale, y, z + (origin[2] - z) * scale)
                try:
                    nav = self.world_scene.preview_navigation_id(point)
                except (ValueError, LookupError):
                    point, nav = npc.position, npc.navigation
                obj.update(position_xz=point[::2], ground_height=point[1], navigation_id=hex(nav))
                self._npc_move_packet(pet.actor, 6, point, nav, 0)
                self._trial_sight_pending = pet.moved = True
                origin = point
        if now < start + spec.delay:
            return
        pet.order = None
        unit = combat.soldiers[pet.summon_key][0]
        targets = self._area_targets(session, combat, origin, spec.radius)
        if victim:
            targets = [victim] if victim in targets else []
        for target in targets[:spec.limit]:
            session.trial_impacts.append(TrialImpact(
                now, target, key, combat.crystals[target].generation, 100 + secrets.randbelow(20),
                soldier_unit=unit, source_effects=tuple(pet.effects), knockdown=combat.skills[key].knockdown))
        if key == DETONATE:
            # Action 3077 creates the blast and dies on frame 11. Keep its
            # model visible through the remaining frames and death motion.
            self._ground_visual(session, key, 602, origin, int(obj["navigation_id"], 16), pet.heading)
            self._soldier_death(session, pet, max(start + spec.duration, now + 1))

    def _soldier_death(self, session, pet, remove_at):
        obj = self.world_scene.refresh_objects[pet.actor]
        obj.pop("summon_owner", None)
        obj["summon_dead"] = True
        session.dying_soldiers[pet.actor] = remove_at
        session.soldier = None
        session.timed_buffs.pop(31533, None)
        session.timed_buffs.pop(13137, None)
        for peer in self.online_by_char_name.values():
            if pet.actor not in peer.preview_visible:
                continue
            for packet in Crystal.death_packets(pet.actor):
                self._queue_world_preview(peer, packet)
            master = peer.visible_summons.pop(pet.actor, None)
            if master is not None:
                self._queue_world_preview(peer, struct.pack(
                    "<BBHBHHHII", 0x71, 0x85, master, 21, pet.actor, 0, 0, 0, 0))

    def _advance_soldier_buff(self, session, pending, combat, now):
        key = pending.skill_id
        effect, spawn = combat.soldier_buffs[key]
        if not pending.soldier_actor and now >= pending.cost_at + (spawn - combat.skills[key].cost_delay):
            if session.soldier is None:
                self._summon_soldier(session, combat.soldiers[key][0], now, key)
            pending.soldier_actor = session.soldier.actor
        if now < pending.release_at:
            return
        skill = combat.skills[key]
        pending.end_at = max(now, pending.start_at + skill.repeat_delay)
        pet = session.soldier
        if pet is None or pet.actor != pending.soldier_actor:
            return
        obj = self.world_scene.refresh_objects[pet.actor]
        if math.dist(session.position_xyz[::2], obj["position_xz"]) > skill.reach:
            return
        before = pet.maximum(combat)
        if key in combat.hit_dispels:
            combat.hit_dispels[key].apply(combat, pet.effects)
        if pet.grant_effect(combat, effect.group, now, effect.duration):
            maximum = pet.maximum(combat)
            if maximum != before:
                pet.health = min(maximum, pet.health + maximum - before)
                self._sync_summon_health(combat, pet)

    def _remove_soldier(self, session):
        self.world_scene.refresh_objects.pop(session.soldier.actor, None)
        session.soldier = None
        session.timed_buffs.pop(31533, None)
        session.timed_buffs.pop(13137, None)
        self._trial_sight_pending = True

    def _advance_soldier(self, session, combat, now):
        pet = session.soldier
        if now >= pet.expires or read_player_attributes(session.saved_entry_blob).get(7, 0) <= 0:
            self._remove_soldier(session)
            return
        if pet.loss_timers:
            if not self._poll_losses(combat, session, now, pet) or session.soldier is not pet:
                return
        expired = [g for g, (_, until) in pet.effects.items() if now >= until]
        if expired:
            before = pet.maximum(combat)
            for group in expired:
                del pet.effects[group]
            maximum = pet.maximum(combat)
            if maximum != before:
                pet.health = min(pet.health, maximum)
                self._sync_summon_health(combat, pet)
        obj = self.world_scene.refresh_objects[pet.actor]
        x, z = obj["position_xz"]
        origin = (x, obj["ground_height"], z)
        rooted = blocks_motion(combat, pet.effects, now)
        if rooted and pet.motion is not None:
            self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
            pet.motion = None
            pet.following = False
        fear = FearWalk.current(combat, pet.effects, now, pet.fear_walk)
        if fear is not pet.fear_walk:
            if pet.motion:
                pet.motion = None
                self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
            pet.following = False
            pet.fear_walk = fear
        if fear:
            if not rooted:
                speed = combat.soldiers[pet.summon_key][0].run_speed * movement_factor(combat, pet.effects, now)
                self._fear_motion(combat, pet.actor, pet, session, origin, speed, now)
            return
        if blocks_cast(combat, pet.effects, now):
            return
        if pet.order is not None:
            self._advance_soldier_order(session, combat, pet, obj, origin, now)
            return
        choices = combat.soldiers[pet.summon_key]
        unit = choices[pet.attack_index]
        if pet.special:
            self._advance_soldier_skill(session, combat, pet, origin, unit, now)
            return
        recalled = math.dist(origin[::2], session.position_xyz[::2]) > unit.recall_distance
        if pet.target is None and not recalled:
            if rooted or not pet.fighting:
                return
            try:
                self._follow_soldier(session, combat, pet, unit, obj, origin, now)
            except (LookupError, ValueError):
                if pet.following:
                    self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
                pet.motion = None
                pet.following = False
            return
        if pet.following:
            self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
            pet.following = False
            pet.motion = None
        target, generation = pet.target or (None, None)
        npc = combat.crystals.get(target)
        if not recalled and (npc is None or npc.health <= 0 or generation != npc.generation
                             or session.preview_visible.get(target) != "npc"):
            if pet.motion is not None:
                self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
            pet.target = pet.release = pet.motion = None
            return
        if (recalled or pet.motion is not None or (pet.release is None and
                combat.horizontal_distance(origin, npc) > unit.reach + unit.size + npc.size)):
            if rooted:
                return
            try:
                self._move_soldier(session, unit, obj, origin, None if recalled else npc, now)
            except (LookupError, ValueError):
                pet.target = pet.release = pet.motion = None
                self._npc_move_packet(pet.actor, 8, origin, int(obj["navigation_id"], 16), .21)
            return
        distance = combat.horizontal_distance(origin, npc)
        if pet.release is not None:
            if now >= pet.release:
                pet.release = None
                if unit.contact:
                    reach, arc = unit.contact[int(pet.marked)]
                    if distance > reach + unit.size + npc.size or not in_arc(origin, npc.position, pet.heading, arc):
                        return
                steps = max(1, int(as_f32(distance) / unit.speed)) if unit.speed else 0
                session.trial_impacts.append(TrialImpact(
                    now + steps * STEP_SECONDS, target, unit.skill, generation,
                    100 + secrets.randbelow(20), soldier_marked=pet.marked, soldier_unit=unit, soldier_actor=pet.actor))
            return
        if now < pet.ready:
            return
        kind, fight = self._soldier_identity(combat, pet)
        for key in session.soldier_auto.get(kind, ()):
            if key not in combat.soldier_bars[fight][1] or trait_excludes_skill(combat, pet.effects, key, now):
                continue
            spec = combat.soldier_skills[key]
            if (now >= session.soldier_cooldowns.get((kind, spec.cooldown_group), 0)
                    and distance <= (spec.radius if spec.area else spec.reach) + unit.size + npc.size):
                self._start_soldier_skill(session, combat, pet, obj, origin, spec, None if spec.area else pet.target, now)
                return
        if len(choices) > 1:
            roll = secrets.randbelow(100)
            for i, unit in enumerate(choices):
                roll -= unit.weight
                if roll < 0:
                    pet.attack_index = i
                    break
        if trait_excludes_skill(combat, pet.effects, unit.skill, now):
            return
        if origin[::2] != tuple(npc.position[::2]):
            pet.heading = obj["portal_yaw"] = world_heading(origin, npc.position)
        body = encode_skill_start(pet.actor, unit.skill, target, 0, secrets.randbits(31), pet.heading,
                                  npc.position[0], npc.position[2], npc.navigation)
        for peer in self.online_by_char_name.values():
            sender = peer.senders[0]
            if pet.actor in peer.preview_visible and nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, body)
        pet.marked = unit.mark in npc.effects
        times = SkillTiming(unit.duration_steps * STEP_SECONDS, (unit.release,)).start(now)
        pet.release, pet.ready = times.releases[0], times.ready_at

    def _next_boss_round(self, run, combat):
        scene = self.world_scene
        if not run.can_advance(scene):
            return False
        if run.boost:
            peer = next((p for p in self.online_by_char_name.values() if p.in_world and p.saved_entry_blob), None)
            if not peer or peer.revive_at is not None or read_player_attributes(peer.saved_entry_blob).get(7, 0) <= 0:
                return False
            changes = run.round_attributes(combat, peer.saved_entry_blob, states=peer.timed_buffs)
            if changes:
                actor = scene.player_auto_ids[peer.character_id]
                packets = [encode_player_attribute(i, v) for i, v in changes.items()]
                packets.extend(struct.pack("<BBHBHHHII", 0x71, 0x85, actor, flag, 100, 0, 0, 0, 0)
                               for i, flag in ((7, 8), (8, 9)) if i in changes)
                sender = peer.senders[0]
                if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                    return False
                try:
                    self._checkpoint_trial_save(peer, update_player_attributes(peer.saved_entry_blob, changes))
                except (ValueError, OSError):
                    return False
                for packet in packets:
                    self._queue_world_preview(peer, packet)
        return run.advance(scene)

    def _follow_idle_summon(self, combat, actor, child, now):
        # SetFollow stores one randomized spacing for the entire lifetime.
        # FollowLogic yields to the NPC's combat task and forced movement.
        owner = combat.crystals[child.summon.master]
        motion = child.follow_motion
        if (not owner.sentry or actor in combat.sentry_fights or child.push_posture or child.push_motion
                or now < max(child.down_until, child.standing_until) or blocks_motion(combat, child.effects, now)):
            if motion:
                child.follow_motion = None
                self._npc_move_packet(actor, 8, child.position, child.navigation, .21)
            return
        witness = next((p for p in self.online_by_char_name.values()
                        if p.in_world and p.preview_visible.get(actor) == "npc"), None)
        if witness is None:
            child.follow_motion = None
            return
        world = self.world_scene
        if motion:
            step = motion.advance(now, actor)
            if step is None:
                return
            child.position, child.navigation = world.straight_ground_move(witness, child.position, step)
            self._publish_npc_position(actor, child.position, child.navigation)
        spacing = child.summon.follow_distance + owner.size
        gap = math.dist(child.position[::2], owner.position[::2])
        if gap <= spacing + .1:
            if motion:
                child.follow_motion = None
                self._npc_move_packet(actor, 8, child.position, child.navigation, .21)
            return
        walking = gap <= spacing + 4.1 and world.refresh_objects[owner.object_id].get("move_method", 0) == 0
        speed = (self._sentry_speed(combat, owner, now) + (.002 if walking else .04))
        speed *= movement_factor(combat, child.effects, now)
        if (motion and motion.speed == speed and child.position != motion.destination
                and math.dist(motion.destination[::2], owner.position[::2]) <= spacing + .1):
            return
        path = world.approach_path(witness, child.position, owner.position)
        end, nav = world.straight_ground_move(witness, child.position, trim_ground_path(path, spacing))
        if end[::2] == child.position[::2] or speed <= 0:
            if motion:
                child.follow_motion = None
                self._npc_move_packet(actor, 8, child.position, child.navigation, .21)
            return
        child.follow_motion = NpcGroundMotion.start(child.position, end, speed, now, actor)
        self._npc_move_packet(actor, 1, end, nav, speed, method=int(not walking))

    def _poll_trial_spawns(self, combat, now):
        # The area refresh timer starts on death. Emptying or abandoning the
        # corpse changes only its removal timer, even if its successor is alive.
        scene = self.world_scene
        for target, crystal in tuple(combat.crystals.items()):
            if crystal.summon and crystal.health:
                if not crystal.summon.active(combat.crystals, now, crystal):
                    self._retire_sentry_summon(target, crystal, now)
                elif crystal.summon.follow_distance:
                    self._follow_idle_summon(combat, target, crystal, now)
            if crystal.remove_at is None or now < crystal.remove_at:
                continue
            for peer in self.online_by_char_name.values():
                if peer.loot_target == target:
                    peer.loot_target = None
            scene.refresh_objects.pop(target, None)
            if crystal.summon or crystal.death_reason in (0, 2, 6):
                # Immediate removal can precede the dead-fighter cleanup tick.
                fight = combat.sentry_fights.pop(target, None)
                if fight is not None:
                    self._end_grapple(fight, crystal)
                    fight.interrupt(stop=True)
            # Detached units can resolve a corpse, never a removed source.
            released = getattr(combat, 'released_units', {}).get(target)
            if released and released[0] is crystal:
                del combat.released_units[target]
            del combat.crystals[target]
            self._trial_sight_pending = True
        run = getattr(scene, "boss_run", None)
        if run is not None and self._next_boss_round(run, combat):
            self._trial_sight_pending = True
        if getattr(scene, "pending_respawns", None):
            for _ in scene.respawn_due(now):
                self._trial_sight_pending = True
        if self._trial_sight_pending:
            self._refresh_preview_sight()

    def _cancel_actions_for_motion(self, session):
        if session.item_motion is not None:
            _, use = session.pending_item_use
            session.pending_item_use = None
            self._finish_item_motion(session, use, cancelled=True)
        self._interrupt_social_action(session)
        self._interrupt_trial_cast(session, moving=True)

    @staticmethod
    def _active_method(pending, combat, now):
        methods = getattr(combat, "motion_methods", {}).get(pending.skill_id, ())
        index = pending.packet[8] & 0x7F
        boundary = pending.method_since or pending.start_at
        for duration, flags in methods[index:]:
            boundary += duration * STEP_SECONDS
            if now + 1e-8 < boundary:
                return flags, boundary
        return 0, None

    def _lucky_number(self, pending, combat, at):
        # BeHit tests bit 17 of the damaging method. Snapshot this on release,
        # before the owner can change methods or begin another cast.
        return bool(self._active_method(pending, combat, at)[0] & 0x20000)

    @staticmethod
    def _cast_motion_policy(pending, now):
        # Movement is a fresh input, never a queued skill or a recovery cancel.
        # Detached impacts have their own lifetime after the actor is free.
        if pending is None or pending.skill_id in BASIC_SKILLS:
            return "cancel"
        # A movement packet may arrive on the boundary before the world poll.
        # Keep the buffered handoff intact until it has actually run.
        if pending.end_at is not None and now >= pending.end_at and pending.next_skill_task is None:
            return "cancel"
        return "continue" if pending.mobile_cast else "locked"

    def _correct_cast_move(self, session, *, predicted):
        pending = session.pending_trial_cast
        if predicted and not pending.motion_blocked and session.manual_motion is None:
            self._sync_ground_stop(session)
            pending.motion_blocked = True

    def _begin_manual_motion(self, session, combat, target, *, echo, policy=None):
        now = time.monotonic()
        if policy is None:
            policy = self._cast_motion_policy(session.pending_trial_cast, now)
        if policy == "locked":
            self._correct_cast_move(session, predicted=not echo)
            return
        motion = session.manual_motion
        if motion is not None and not motion.skill_movement:
            # A turn can arrive before the world poll at the five-tick boundary.
            # Consume the previous leg first or a stream of turns loses entire steps.
            if self._advance_ground_motion(session, motion, now):
                session.manual_motion = None
                session.moving = False
        origin = tuple(session.position_xyz)
        destination, navigation = self.world_scene.straight_ground_move(session, origin, target)
        actor = self.world_scene.player_auto_ids[session.character_id]
        model = read_player_attributes(session.saved_entry_blob)[0]
        speed = self._ground_speed(session, combat, model, now)
        if policy == "cancel":
            self._cancel_actions_for_motion(session)
        else:
            # SetCurMoveTask backs up the pending skill task and TaskLogic
            # restores it after the move. Only cancel automatic pursuit.
            session.trial_repeat = None
            if not session.pending_trial_cast.started:
                session.pending_trial_cast.facing = None
        if (origin[0], origin[2]) == (destination[0], destination[2]):
            session.manual_motion = None
            self._sync_ground_stop(session)
            return
        if (session.manual_motion is motion and motion is not None and not motion.skill_movement
                and motion.destination == tuple(destination) and motion.speed == speed):
            return
        session.stopped_leg = None
        session.manual_motion = GroundMotion(origin, tuple(destination), speed,
                                             GroundMotion.update_count(now, actor))
        session.moving = True
        session.yaw = world_heading(origin, destination)
        self._broadcast_trial_move(session, 0x81, destination, navigation, speed, echo=echo)

    def _advance_ground_motion(self, session, motion, now):
        actor = self.world_scene.player_auto_ids[session.character_id]
        due = motion.update_count(now, actor)
        if not motion.skill_movement and session.saved_entry_blob is not None and due > motion.last_update:
            combat = self.world_scene.trial_combat
            model = read_player_attributes(session.saved_entry_blob)[0]
            # Movement runs before expiry cleanup. Split a late poll into
            # runs of equal speed without changing the five-tick cadence.
            sample_at = (due * 5 - actor) * STEP_SECONDS
            if due > motion.last_update + 1:
                effects = getattr(combat, "effects_by_group", {})
                deadlines = {end for group, (_, end) in session.timed_buffs.items()
                             if end <= sample_at and group in effects and (1, 28) in effects[group].modifiers}
                for end in sorted(deadlines):
                    before = end - 1e-7
                    if motion.update_count(before, actor) > motion.last_update:
                        motion.speed = self._ground_speed(session, combat, model, before)
                        motion.advance(before, actor)
            motion.speed = self._ground_speed(session, combat, model, sample_at)
        destination = motion.advance(now, actor)
        if destination is None:
            return False
        xyz, _ = self.world_scene.straight_ground_move(session, session.position_xyz, destination)
        self._commit_ground_position(session, xyz)
        return destination == motion.destination

    def _commit_ground_position(self, session, xyz):
        session.rust_position = self.position_worker.move(session.character_id, session.rust_position, xyz)
        session.position_xyz = list(session.rust_position.xyz)
        self.world_scene.update_member(session, session.position_xyz)
        if session.talker_id is not None and not self.world_scene.entry_script.near_teacher(session.position_xyz):
            self._end_novice_dialog(session)
        self._refresh_preview_sight()

    def _broadcast_trial_move(self, session, mode, xyz, navigation, speed, *, echo=True):
        actor = self.world_scene.player_auto_ids[session.character_id]
        packet = struct.pack("<BBHBfffQf", 0x71, 0x81, actor, mode, *xyz, navigation, speed)
        for peer in self._combat_viewers(session, actor):
            if peer is session and not echo:
                continue
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) < sender.window:
                self._queue_world_preview(peer, packet)

    def _ground_speed(self, session, combat, model, now=None):
        column = 38 if session.in_fight else (23 if session.move_method == 1 else 22)
        speed = parse_float(combat.character_appearance(model)[column]) / 1000
        speed *= movement_factor(combat, session.timed_buffs, now)
        if not math.isfinite(speed) or speed <= 0:
            raise ValueError("invalid ground movement speed")
        return speed

    def _begin_trial_approach(self, session, combat, target, now, skill_id, aim=None):
        if (self.position_worker is None or session.rust_position is None
                or blocks_motion(combat, session.timed_buffs, now)):
            return False
        crystal = aim or self._trial_target(session, combat, skill_id, target)
        if crystal is None:
            return False
        looting = skill_id == LOOT_SKILL
        origin = tuple(session.position_xyz)
        try:
            model = read_player_attributes(session.saved_entry_blob)[0]
            if looting:
                # TaskLogic passes table 23 key 123 minus 0.1 directly to SetMoveStatusEx.
                stop = as_f32(as_f32(combat.loot_reach) - as_f32(0.1))
            else:
                skill = combat.skills[skill_id]
                reach = as_f32(as_f32(skill.reach) + as_f32(combat.character_size(model)))
                reach = as_f32(reach + as_f32(crystal.size))
                stop = as_f32(as_f32(0.9) * reach)
            stopping_distance = as_f32(stop + as_f32(0.001))
            path = self.world_scene.approach_path(session, origin, crystal.position)
            destination = trim_ground_path(path, stopping_distance)
            destination, navigation = self.world_scene.straight_ground_move(session, origin, destination)
            start_nav = self.world_scene.preview_navigation_id(origin)
            speed = self._ground_speed(session, combat, model, now)
            if looting:
                if not combat.in_ground_range(session.saved_entry_blob, destination, crystal, combat.loot_reach):
                    return False
            elif not combat.in_cast_range(session.saved_entry_blob, destination, crystal, skill):
                return False
        except (LookupError, ValueError):
            return False
        sender = session.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) + 3 > sender.window:
            return False
        actor = self.world_scene.player_auto_ids[session.character_id]
        motion = GroundMotion(origin, tuple(destination), speed, GroundMotion.update_count(now, actor))
        session.manual_motion = None
        session.trial_approach = TrialApproach(target, crystal.generation, skill_id, motion, aim)
        session.trial_repeat = None
        # Captured 4007 frames 550–552 sync the current position before giving the movement target.
        self._queue_world_preview(session, struct.pack("<BBHBfffQf", 0x71, 0x81, actor, 8, *origin, start_nav, 0.21))
        self._queue_world_preview(session, encode_skill_stop(actor, session.action_seed, session.yaw))
        session.moving = True
        session.yaw = world_heading(origin, destination)
        self._broadcast_trial_move(session, 1, destination, navigation, speed)
        return True

    def _stop_trial_approach(self, session):
        session.trial_approach = None
        self._sync_ground_stop(session)

    def _sync_ground_stop(self, session):
        session.moving = False
        try:
            navigation = self.world_scene.preview_navigation_id(session.position_xyz)
        except (LookupError, ValueError):
            return
        self._broadcast_trial_move(session, 8, session.position_xyz, navigation, 0.21)

    def _advance_trial_approach(self, session, combat, now):
        approach = session.trial_approach
        target = approach.target
        crystal = approach.aim or self._trial_target(session, combat, approach.skill_id, target)
        looting = approach.skill_id == LOOT_SKILL
        if (crystal is None or crystal.generation != approach.generation
                or (looting and not combat.owns_drop(session.character_id, target, save=session.saved_entry_blob, now=now))
                or (not looting and approach.skill_id not in REVIVE_SKILLS and (crystal.health <= 0) != (approach.skill_id == 5006))
                or (approach.aim is None and approach.skill_id not in HEAL_SKILLS
                    and session.preview_visible.get(target) != "npc")):
            self._interrupt_trial_cast(session, basic_only=True)
            self._send_trial_cast_failure(session, 0x94, release_intent=True)
            return
        if self._advance_ground_motion(session, approach.motion, now):
            self._stop_trial_approach(session)
            if looting:
                self._open_trial_loot(session, target, now, arrived=True)
                return
            task = {"skill_id": approach.skill_id, "target_id": target}
            if approach.aim is not None:
                task["aim"] = approach.aim
            if not self._begin_trial_cast(session, task, now, repeat=True):
                reason = self._trial_cast_rejection(session, combat, task)
                self._send_trial_cast_failure(session, reason or 0x93, release_intent=True)

    def _set_guard(self, session, since):
        if session.guard_since == since:
            return
        session.guard_since = since
        actor = self.world_scene.player_auto_ids[session.character_id]
        packet = struct.pack("<BBHBii", 0x71, 0x8E, actor, 6 if since is not None else 0, 0, 0)
        for peer in self._combat_viewers(session, actor):
            self._queue_world_preview(peer, packet)

    def _skill_motion(self, session, now, distance, rotation, speed):
        origin = tuple(session.position_xyz)
        actor = self.world_scene.player_auto_ids[session.character_id]
        angle = math.radians(session.yaw + rotation - 270)
        for steps in range(math.ceil(distance / speed), 0, -1):
            length = min(distance, steps * speed)
            target = (origin[0] + length * math.cos(angle), origin[1], origin[2] - length * math.sin(angle))
            try:
                destination, nav = self.world_scene.straight_ground_move(session, origin, target)
            except (LookupError, ValueError):
                continue
            session.stopped_leg = None
            session.manual_motion = GroundMotion(origin, tuple(destination), speed,
                                                 GroundMotion.update_count(now, actor), skill_movement=True)
            session.moving = True
            self._broadcast_trial_move(session, 8, destination, nav, speed)
            break

    def _grant_sword_buff(self, session, combat, group, now):
        if group in PENETRATION_GROUPS:
            for other in tuple(session.timed_buffs):
                if other in PENETRATION_GROUPS:
                    del session.timed_buffs[other]
        self._grant_player_effect(session, combat, group, now, combat.sword_states[group][0])

    def _grant_player_effect(self, session, combat, group, now, seconds):
        if resists_effect(combat, defensive_states(combat, session, now), group, now):
            return False
        serial = self._state_slot(session, required=False)
        if serial is None:
            return False
        duration = state_duration(combat, group, seconds, session.timed_buffs, now,
                                  player_save=session.saved_entry_blob)
        if duration < seconds:
            actor = self.world_scene.player_auto_ids[session.character_id]
            session.pending_resists.append((actor, None, seconds - duration))
        self._set_timed_buff(session, group, now + duration, serial=serial)
        return True

    @staticmethod
    def _set_timed_buff(session, group, until, *, serial=None):
        session.buff_serial = NativeGatewayServer._state_slot(session) if serial is None else serial
        session.timed_buffs[group] = session.buff_serial, until

    def _advance_escape(self, session, pending, combat, now):
        skill = combat.skills[ESCAPE]
        delay, change = combat.escape
        if not pending.jump_checked and now >= pending.cost_at + delay:
            owner = session.character_id, session.client_id
            for fight in combat.sentry_fights.values():
                if owner in fight.targets:
                    old = fight.targets[owner]
                    fight.targets[owner] = old - old * (-change) // 100
            pending.jump_checked = True
        if now >= pending.release_at:
            self._training_event("escape", ESCAPE, 0, has_point=pending.aim is not None,
                                 distance=round(math.dist(session.position_xyz[::2], pending.aim.position[::2]), 3)
                                 if pending.aim else 0)
            if pending.aim and self.position_worker is not None and session.rust_position is not None:
                point = pending.aim.position
                moved = self.position_worker.move(session.character_id, session.rust_position, point)
                session.rust_position = moved
                session.position_xyz = list(moved.xyz)
                self.world_scene.update_member(session, session.position_xyz)
                self._broadcast_trial_move(session, 6, moved.xyz, pending.aim.navigation, 0)
                self._trial_sight_pending = True
            pending.end_at = max(now, pending.start_at + skill.repeat_delay)

    def _advance_ring_flight(self, session, combat, unit, now):
        if now < unit.at:
            return
        target = unit.target
        key = unit.skill
        npc = self._trial_target(session, combat, key, target)
        if not npc or not npc.health or npc.generation != unit.generation:
            session.method_units.remove(unit)
            return
        if key == 3114:
            peer = npc.peer
            if not self._direct_heal(combat, session, peer, target, key, unit.at, unit.heal_roll):
                return
            state = combat.ring_heal
            self._grant_player_effect(peer, combat, state.group, now, state.duration)
            peer.ring_recovery = now + 1
            limit, radius = combat.heal_bounce
        else:
            session.trial_impacts.append(TrialImpact(
                unit.at, target, key, npc.generation, 100 + secrets.randbelow(20)))
            limit, radius = combat.bounce
        unit.visited += (target,)
        if key == 3124:
            delay, radius, speed, limit = combat.split_ring
            others = [i for i in self._area_targets(session, combat, npc.position, radius) if i != target]
            for i in others[:limit]:
                other = combat.crystals[i]
                travel = max(1, int(combat.horizontal_distance(npc.position, other)/speed))*STEP_SECONDS
                session.trial_impacts.append(TrialImpact(
                    unit.at + delay + travel, i, key, other.generation, 100 + secrets.randbelow(20)))
        elif len(unit.visited) < limit:
            if key == 3114:
                candidates = self.world_scene.player_auto_ids.values()
            else:
                candidates = self._area_targets(session, combat, npc.position, radius)
            choices = []
            for i in candidates:
                if i in unit.visited:
                    continue
                other = self._trial_target(session, combat, key, i)
                if other and other.health:
                    distance = combat.horizontal_distance(npc.position, other)
                    if distance <= radius + other.size:
                        choices.append((distance, i, other.generation))
            if choices:
                distance, unit.target, unit.generation = min(choices)
                unit.at += combat.skills[key].travel_delay(distance)
                return
        session.method_units.remove(unit)

    def _ring_leap(self, session, combat, pending, now):
        distance, speed, mark, threat = combat.leap
        if not pending.jump_checked:
            self._skill_motion(session, now, distance, 0, speed)
            pending.jump_checked = True
        if not pending.melee_hits and now >= pending.start_at + mark:
            chain = combat.jump_chain
            current = next((i for i, e in enumerate(chain) if e.group in session.timed_buffs), -1)
            if current >= 0:
                del session.timed_buffs[chain[current].group]
            state = chain[min(current+1, len(chain)-1)]
            self._grant_player_effect(session, combat, state.group, now, state.duration)
            pending.melee_hits = 1
        if now >= pending.start_at + threat:
            owner = session.character_id, session.client_id
            for fight in combat.sentry_fights.values():
                if owner in fight.targets:
                    fight.targets[owner] -= fight.targets[owner]*5//100
            pending.end_at = pending.start_at + combat.skills[3102].repeat_delay

    def _add_ring_mark(self, session, combat, now, *, full=False):
        chain = combat.skills[3095].seals
        index = len(chain.groups) - 1 if full else min(chain.stacks(session.seal_group), len(chain.groups)-1)
        session.seal_group = chain.groups[index]
        session.seal_serial = self._state_slot(session)
        session.seal_until = now + chain.durations[index]

    def _advance_series(self, session, pending, combat, npc, now):
        stages = combat.series[pending.skill_id]
        if pending.skill_id == 3112:
            while pending.sword_step < len(combat.ring_marks) and now >= pending.start_at + combat.ring_marks[pending.sword_step]:
                self._add_ring_mark(session, combat, now)
                pending.sword_step += 1
        while pending.melee_hits < len(stages):
            stage = stages[pending.melee_hits]
            if now < pending.start_at + stage.release:
                return
            pending.melee_hits += 1
            distance = combat.horizontal_distance(session.position_xyz, npc)
            if pending.skill_id == 3112 and pending.melee_hits == 2:
                origin = tuple(session.position_xyz)
                direction = (((npc.position[0] - origin[0]) / distance, (npc.position[2] - origin[2]) / distance)
                             if distance else (0.0, 1.0))
                session.method_units.append(LineShot(3112, origin, direction, now, False,
                                                     combat.line_shots[3112, False], stage=2))
                continue
            travel = max(1, int(as_f32(distance) / stage.speed)) * STEP_SECONDS if stage.speed else 0
            session.method_units.append(StageRelease(
                pending.skill_id, pending.melee_hits, pending.target, pending.generation,
                tuple(npc.position) if stage.at_target else tuple(session.position_xyz), now + travel + stage.delay))
        pending.end_at = pending.start_at + combat.skills[pending.skill_id].repeat_delay

    def _resolve_series_release(self, session, combat, unit):
        npc = combat.crystals.get(unit.target)
        if (npc is None or npc.generation != unit.generation or not npc.health
                or session.preview_visible.get(unit.target) != "npc"):
            return
        stage = combat.series[unit.skill][unit.stage - 1]
        origin = npc.position if stage.speed else unit.position
        if stage.radius and combat.horizontal_distance(origin, npc) > stage.radius + npc.size:
            return
        targets = [unit.target]
        if stage.limit > 1:
            targets.extend(i for i in self._area_targets(session, combat, origin, stage.radius) if i != unit.target)
        for target in targets[:stage.limit]:
            session.trial_impacts.append(TrialImpact(
                unit.at, target, unit.skill, combat.crystals[target].generation, 100 + secrets.randbelow(20),
                knockdown=stage.knockdown, launch_height=stage.height, stage=unit.stage))

    def _plan_npc_shift(self, session, combat, npc, shift, now, *, damaged):
        # BeHit requires neutral status and checks trait 29 after break-on-hit removal.
        if shift.mode == "push":
            if npc.push_posture or npc.down_until or npc.standing_until:
                return None
            retained = {g: active for g, active in npc.effects.items() if not damaged or not breaks_on_hit(combat, g)}
            if resists_posture(combat, retained, now):
                return None
        return self._plan_target_shift(session, combat, shift, session.position_xyz, npc.position, session.yaw, now)

    def _displace_target(self, combat, target, npc, plan, now):
        posture, point, navigation = plan
        if npc.training_dummy and npc.station_home is None:
            npc.station_home = npc.position, npc.navigation
        if posture:
            npc.push_posture = posture
            npc.push_navigation = navigation
            npc.push_motion = NpcGroundMotion.start(npc.position, point, combat.push_speed, now, target, skill_movement=True)
        else:
            self._relocate_trial_target(target, npc, point, navigation)

    def _advance_npc_push(self, actor, npc, now):
        # The status timer and the five-tick movement schedule are independent.
        if npc.push_posture and now >= npc.push_posture.until:
            following = npc.push_posture.following(STEP_SECONDS)
            npc.push_posture = None
            if following:
                npc.down_until = following.until
        motion = npc.push_motion
        if motion is None:
            return
        point = motion.advance(now, actor)
        if point is None:
            return
        if point == motion.destination:
            npc.push_motion = None
            navigation = npc.push_navigation
        else:
            try:
                navigation = self.world_scene.preview_navigation_id(point)
            except (LookupError, ValueError):
                npc.stop_push()
                self._npc_move_packet(actor, 8, npc.position, npc.navigation, 0)
                return
        npc.position, npc.navigation = point, navigation
        self._publish_npc_position(actor, point, navigation)

    def _relocate_trial_target(self, target, npc, point, navigation):
        npc.stop_push()
        npc.position, npc.navigation = point, navigation
        self._broadcast_relocation(target, point, navigation)

    def _publish_npc_position(self, target, point, navigation):
        world = self.world_scene
        x, y, z = point
        world.refresh_objects[target] = dict(world.refresh_objects[target], position_xz=(x, z),
                                             ground_height=y, navigation_id=hex(navigation))
        self._trial_sight_pending = True

    def _broadcast_relocation(self, target, point, navigation):
        self._publish_npc_position(target, point, navigation)
        self._npc_move_packet(target, 6, point, navigation, 0)

    def _advance_line(self, session, combat, line, now):
        if line.soldier_actor and (not session.soldier or session.soldier.actor != line.soldier_actor):
            session.method_units.remove(line)
            return
        path = line.path
        last = math.ceil(path.reach / path.speed)
        while now >= line.launched + line.next_step * STEP_SECONDS:
            due = line.launched + line.next_step * STEP_SECONDS
            arrived = line.next_step >= last
            end = min(path.reach, line.next_step * path.speed)
            # Phase 1 runs at creation and on its interval. Phase 4 is optional.
            width = path.final_radius if arrived else path.radius
            selected = path.final_selected if arrived else path.selected
            contacts = []
            if width is not None:
                for target, npc in combat.crystals.items():
                    if not npc.health or target in line.hits or session.preview_visible.get(target) != "npc":
                        continue
                    if selected and line.locked_target != (target, npc.generation):
                        continue
                    x = npc.position[0] - line.start[0]
                    z = npc.position[2] - line.start[2]
                    dx, dz = line.direction
                    along = x * dx + z * dz
                    if along < 0:
                        continue
                    distance = max(line.progress, min(end, along))
                    if math.hypot(x - distance * dx, z - distance * dz) <= width + npc.size:
                        contacts.append((along, target, npc.generation))
            for _, target, generation in sorted(contacts)[:path.limit - len(line.hits)]:
                line.hits.add(target)
                if line.soldier_actor:
                    spec = combat.soldier_skills[line.skill]
                    down, height = spec.down, spec.height
                else:
                    spec = combat.series[line.skill][line.stage-1] if line.stage else combat.skills[line.skill]
                    down, height = spec.knockdown, 0
                session.trial_impacts.append(TrialImpact(
                    due, target, line.skill, generation, 100 + secrets.randbelow(20),
                    knockdown=down, launch_height=height, soldier_actor=line.soldier_actor,
                    soldier_unit=line.soldier_unit, spell_percent=line.spell_percent, stage=line.stage,
                    boosted=line.boosted, lucky=line.lucky))
            if arrived or (len(line.hits) >= path.limit and not path.returns):
                if path.returns and not line.returning:
                    dx, dz = line.direction
                    x, y, z = line.start
                    line.start = (x + path.reach*dx, y, z + path.reach*dz)
                    line.direction = -dx, -dz
                    line.progress = 0
                    line.launched, line.next_step = due, 0
                    line.returning = True
                    line.hits.clear()
                    continue
                session.method_units.remove(line)
                return
            line.progress = end
            line.next_step = min(last, line.next_step + path.interval)

    def _poll_method_units(self, session, combat, now):
        for unit in tuple(session.method_units):
            if isinstance(unit, SoulHealing):
                if now >= unit.at:
                    radius = combat.skills[5043].contact_reach
                    if math.dist(session.position_xyz[::2], unit.point[::2]) <= radius:
                        if not self._soul_heal(session, combat, 5043, unit.at, unit.heal_roll, unit.percent):
                            continue
                    session.method_units.remove(unit)
                continue
            if isinstance(unit, GroundPulse):
                self._advance_ground_pulse(session, combat, unit, now)
                continue
            if isinstance(unit, CharmFlight):
                self._charm_arrival(session, combat, unit, now)
                continue
            if isinstance(unit, ThunderSeed):
                self._burst_seed(session, combat, unit, now)
                continue
            if isinstance(unit, WindTrap):
                if now >= unit.at:
                    skill = combat.skills[4102]
                    targets = self._area_targets(session, combat, unit.point, combat.wind_trap[1])
                    for target in targets[:skill.target_limit]:
                        session.trial_impacts.append(TrialImpact(
                            unit.at, target, 4102, combat.crystals[target].generation, 100 + secrets.randbelow(20),
                            knockdown=skill.knockdown, launch_height=skill.launch_height, boosted=unit.boosted))
                    session.method_units.remove(unit)
                continue
            if isinstance(unit, RingFlight):
                self._advance_ring_flight(session, combat, unit, now)
                continue
            if isinstance(unit, GhostField):
                self._advance_ghost_field(session, combat, unit, now)
                continue
            if isinstance(unit, LineShot):
                self._advance_line(session, combat, unit, now)
                continue
            if isinstance(unit, StageRelease):
                if now >= unit.at:
                    self._resolve_series_release(session, combat, unit)
                    session.method_units.remove(unit)
                continue
            spec = unit.spec
            skill = combat.skills[unit.skill]
            if unit.skill == 2019 and unit.target:
                if now < unit.first:
                    continue
                npc = combat.crystals.get(unit.target)
                if npc is None or not npc.health or npc.generation != unit.generation:
                    session.method_units.remove(unit)
                    continue
                unit.origin = tuple(npc.position)
                unit.target = 0
            while unit.step < len(spec.delays):
                due = unit.first + spec.delays[unit.step] * STEP_SECONDS
                if now < due:
                    break
                unit.step += 1
                if unit.skill in GROUND_SKILLS or unit.skill in (2019, 4027) or (unit.skill == 4100 and not unit.target):
                    targets = self._area_targets(session, combat, unit.origin, spec.radius)[:spec.limit]
                else:
                    npc = combat.crystals.get(unit.target)
                    if (npc is None or not npc.health or npc.generation != unit.generation
                            or session.preview_visible.get(unit.target) != "npc"):
                        unit.step = len(spec.delays)
                        break
                    # A flying child homes on the primary target. Stationary children
                    # retain the launch location and must check contact at each event.
                    if not skill.travel_per_step and combat.horizontal_distance(unit.origin, npc) > spec.radius + npc.size:
                        continue
                    targets = (unit.target,)
                for target in targets:
                    npc = combat.crystals[target]
                    session.trial_impacts.append(TrialImpact(
                        due, target, unit.skill, npc.generation, 100 + secrets.randbelow(20),
                        spell_percent=unit.spell_percent, knockdown=skill.knockdown, dispel=spec.dispel,
                        critical_branch=unit.critical_branch, lucky=unit.lucky))
            if unit.step == len(spec.delays):
                session.method_units.remove(unit)

    def _apply_practice_buff(self, session, combat, pending, now):
        key = pending.skill_id
        save = session.saved_entry_blob
        rank = read_player_skills(save)[key]
        effect = combat.buffs[key, rank]
        if key == 2038:
            maximum = combat._vital_limits(save, read_player_attributes(save), session.timed_buffs)[1]
            result = combat.restore_health(save, 0, maximum * combat.free_stamina_percent // 100, recipient_states=session.timed_buffs)
            if not self._deliver_heal(session, session, self.world_scene.player_auto_ids[session.character_id], result):
                return
        if key in combat.hit_dispels:
            combat.hit_dispels[key].apply(combat, session.timed_buffs)
        replace_effect(combat, session.timed_buffs, effect)
        self._grant_player_effect(session, combat, effect.group, now, effect.duration)
        if effect.group in combat.shields:
            self._grant_shield(session, combat, effect.group)
        if effect.group in combat.mana_pulses:
            session.next_mana_pulse = now + combat.mana_pulses[effect.group][0]
        pending.end_at = max(now, pending.start_at + combat.skills[key].repeat_delay)

    @staticmethod
    def _grant_shield(session, combat, group):
        save = session.saved_entry_blob
        base, scale = combat.shields[group]
        gear = flat_equipment_attributes(combat, save)
        spirit = primary_stat(combat, session.timed_buffs, 2, read_player_attributes(save)[5] + gear[2])
        power = spirit // 10 + modifier(combat, session.timed_buffs, 0, 22)
        session.shield_remaining = base + power * scale // 10000

    def _pulse_mana(self, session, combat, group, until, now):
        interval, amount = combat.mana_pulses[group]
        count = 1 + int((min(now, until) - session.next_mana_pulse) // interval)
        if count <= 0:
            return True
        save = session.saved_entry_blob
        attrs = read_player_attributes(save)
        spirit = primary_stat(combat, session.timed_buffs, 2, attrs[5] + flat_equipment_attributes(combat, save)[2])
        maximum = spirit * 10 + attrs.get(13, 0)
        value = min(maximum, attrs[8] + count * amount)
        if value > attrs[8]:
            sender = session.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                return False
            self._checkpoint_trial_save(session, update_player_attribute(save, 8, value))
            self._queue_world_preview(session, encode_player_attribute(8, value))
        session.next_mana_pulse += count * interval
        return True

    def _apply_charm(self, session, combat, pending, peer, now):
        key = pending.skill_id
        if key == 5026:
            combat.hit_dispels[key].apply(combat, peer.timed_buffs)
            return True
        states = combat.soul_effects if key in SOUL_CHARMS else combat.charms
        effect = states[key, read_player_skills(session.saved_entry_blob)[key]]
        if key == 5055:
            groups = set(peer.timed_buffs)
            groups.add(effect.group)
            bonus = health_bonus(combat, peer, groups)
            base = combat._vital_limits(peer.saved_entry_blob, read_player_attributes(peer.saved_entry_blob))[0]
            result = combat.restore_health(peer.saved_entry_blob, base * combat.boost_heal // 100, hp_bonus=bonus)
            if not self._deliver_heal(session, peer, pending.target, result):
                return False
        if key == 5036:
            combat.hit_dispels[key].apply(combat, peer.timed_buffs)
            peer.statue_at = now + combat.statue_pulse[0]
        if key == 5066:
            peer.longevity_at = now
        replace_effect(combat, peer.timed_buffs, effect)
        self._grant_player_effect(peer, combat, effect.group, now, effect.duration)
        return True

    def _trigger_longevity(self, combat, peer, now):
        if now < peer.longevity_at:
            return
        for group, (_, until) in peer.timed_buffs.items():
            if group not in getattr(combat, "longevity", {}) or until <= now:
                continue
            effect, interval, amount, stamina = combat.longevity[group]
            result = combat.restore_health(peer.saved_entry_blob, amount, stamina, recipient_states=peer.timed_buffs)
            if self._deliver_heal(peer, peer, self.world_scene.player_auto_ids[peer.character_id], result):
                del peer.timed_buffs[group]
                peer.longevity_at = now + interval
                if effect:
                    self._set_timed_buff(peer, effect.group, until)
            return

    def _charm_arrival(self, session, combat, flight, now):
        if now < flight.at:
            return
        pending = flight.cast
        target = self._trial_target(session, combat, pending.skill_id, flight.target)
        if target and target.generation == flight.generation:
            if pending.skill_id == 5066:
                if not self._apply_trial_heal(session, pending, combat, target.peer, flight.at):
                    return
            if not self._apply_charm(session, combat, pending, target.peer, now):
                return
        session.method_units.remove(flight)

    def _pulse_statue(self, session, combat, actor, until, now):
        interval, hp, mana = combat.statue_pulse
        while session.statue_at and session.statue_at <= min(now, until):
            save = session.saved_entry_blob
            result = combat.restore_health(save, hp, hp_bonus=health_bonus(combat, session))
            updated, private, actual, ratio = result
            attrs = read_player_attributes(save)
            spirit = primary_stat(combat, session.timed_buffs, 2, attrs[5] + flat_equipment_attributes(combat, save)[2])
            value = min(10 * spirit + attrs.get(13, 0), attrs[8] + mana)
            if value > attrs[8]:
                updated = update_player_attribute(updated, 8, value)
                private.append(encode_player_attribute(8, value))
            if not self._deliver_heal(session, session, actor, (updated, private, actual, ratio)):
                return False
            session.statue_at += interval
        return True

    def _cancel_player_buff(self, session, serial):
        # CTS_JM_DelState carries the owner's local state slot, not a group ID.
        # SStateGroup::IsBuff accepts only categories 11..19 in table 205.
        combat = self.world_scene.trial_combat
        if not combat or not 1 <= serial <= 100:
            return
        group = next((g for g, (slot, _) in session.timed_buffs.items() if slot == serial), None)
        if group is None:
            if session.seal_group and session.seal_serial == serial:
                group = session.seal_group
            elif session.self_group and session.self_serial == serial:
                group = session.self_group
            else:
                return
        if not 11 <= int(combat.manager.table(205).row(group).cells[4] or 0) <= 19:
            return
        if session.seal_group and session.seal_serial == serial:
            session.seal_group = session.seal_until = 0
            session.fury_tick = session.resonance_tick = None
        elif session.self_group and session.self_serial == serial:
            session.self_group = session.self_since = session.self_until = 0
            session.vigour_tick = None
        else:
            for family, cycle in tuple(session.healing_cycles.items()):
                if cycle.state.group == group:
                    del session.healing_cycles[family]
            if group in combat.shields:
                session.shield_remaining = 0
            if group in combat.mana_pulses:
                session.next_mana_pulse = 0
            if self._expire_limits(session, combat, group):
                del session.timed_buffs[group]
            else:
                # Let the expiry loop retry the attribute clamp once writable.
                session.timed_buffs[group] = serial, time.monotonic()
        self._training_event("cancel_buff", 0, 0, group=group, serial=serial)

    def _expire_limits(self, session, combat, group):
        if not (any(modifier(combat, (group,), 0, stat) for stat in (1, 2, 4))
                or any(modifier(combat, (group,), 1, stat) for stat in (1, 2, 3, 4))):
            return True
        remaining = set(session.timed_buffs) - {group}
        return self._reset_limits(session, combat, remaining, stamina_limit=bool(modifier(combat, (group,), 1, 3)))

    def _reset_limits(self, session, combat, remaining, *, stamina_limit, health_only=False):
        save = session.saved_entry_blob
        attrs = read_player_attributes(save)
        hp, stamina = combat._vital_limits(save, attrs, remaining)
        limits = [(7, hp)]
        if not health_only:
            spirit = primary_stat(combat, remaining, 2, attrs[5] + flat_equipment_attributes(combat, save)[2])
            limits.append((8, 10 * spirit + attrs.get(13, 0)))
        if stamina_limit:
            limits.append((10, stamina))
        changes = [(i, v) for i, v in limits if attrs.get(i, 0) > v]
        sender = session.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) + len(changes) > sender.window:
            return False
        if changes:
            for i, value in changes:
                save = update_player_attribute(save, i, value)
            self._checkpoint_trial_save(session, save)
            for i, value in changes:
                self._queue_world_preview(session, encode_player_attribute(i, value))
        return True

    def _poll_player_effects(self, session, combat, now):
        if session.loss_timers and not self._poll_losses(combat, session, now):
            return
        if not session.sword_fields and not session.buff_serial:
            return
        for zone in tuple(session.sword_fields):
            origin, first, pulses = zone
            duration, interval, radius, limit = combat.array
            while pulses * interval < duration and now >= first + (pulses + 1) * interval * STEP_SECONDS:
                pulses += 1
                for target in self._area_targets(session, combat, origin, radius)[:limit]:
                    self._sword_hit(session, combat, target, ARRAY_SKILL, first + pulses * interval * STEP_SECONDS, 100)
            if pulses * interval >= duration:
                session.sword_fields.remove(zone)
            else:
                zone[2] = pulses
        if not session.buff_serial:
            return
        # Match next_loss's deadline for the last pulse and removal.
        # A callback can accumulate a few ulps over the raw frame time.
        deadline = now + CONTACT_EPSILON
        if session.healing_cycles:
            self._poll_regeneration(session, combat, deadline)
        actor = self.world_scene.player_auto_ids[session.character_id]
        for group, (_, until) in tuple(session.timed_buffs.items()):
            if group == 93 and not self._pulse_statue(session, combat, actor, until, deadline):
                continue
            if group == 13507 and session.ring_recovery:
                while session.ring_recovery <= min(deadline, until):
                    save = session.saved_entry_blob
                    cap = combat._vital_limits(save, read_player_attributes(save), session.timed_buffs)[1]
                    result = combat.restore_health(save, 0, cap * combat.ring_stamina // 100, recipient_states=session.timed_buffs)
                    if not self._deliver_heal(session, session, actor, result):
                        break
                    session.ring_recovery += 1
                if session.ring_recovery <= min(deadline, until):
                    continue
            if group in getattr(combat, "mana_pulses", {}) and deadline >= session.next_mana_pulse:
                if not self._pulse_mana(session, combat, group, until, deadline):
                    continue
            if deadline >= until:
                if not self._expire_limits(session, combat, group):
                    continue
                del session.timed_buffs[group]
                lower = getattr(combat, "blood_decay", {}).get(group)
                while lower:
                    until += combat.effects_by_group[lower].duration
                    if deadline < until:
                        self._set_timed_buff(session, lower, until)
                        break
                    lower = combat.blood_decay.get(lower)
        for peer in self._combat_viewers(session, actor):
            old = {g for a, g in peer.visible_buffs if a == actor}
            for group in sorted(old | session.timed_buffs.keys()):
                previous = peer.visible_buffs.get((actor, group))
                serial, until = session.timed_buffs.get(group, (None, 0))
                if serial == previous:
                    continue
                sender = peer.senders[0]
                if nt.seq_distance(sender.next_sequence, sender.base) + bool(previous) + bool(serial) > sender.window:
                    continue
                if previous:
                    self._queue_world_preview(peer, encode_sword_state(actor, (group, previous), remove=True))
                    del peer.visible_buffs[actor, group]
                if serial:
                    self._queue_world_preview(peer, encode_sword_state(
                        actor, (group, serial), remove=False, duration=self._state_duration(until, now)))
                    peer.visible_buffs[actor, group] = serial

    @staticmethod
    def _skill_targets(session, combat, origin, *, radius, ground=False, **options):
        candidates = ((key, npc) for key, npc in combat.crystals.items()
                      if session.preview_visible.get(key) == "npc")
        query = None
        if ground:
            def query(npc, reach):
                return combat.in_ground_range(session.saved_entry_blob, origin, npc, reach)
        return select_targets(candidates, origin, radius=radius, in_range=query, **options)

    @classmethod
    def _area_targets(cls, session, combat, origin, radius):
        return [target for target, _ in cls._skill_targets(session, combat, origin, radius=radius, by_id=True)]

    @staticmethod
    def _sword_hit(session, combat, target, key, at, percent, knockdown=0):
        npc = combat.crystals[target]
        session.trial_impacts.append(TrialImpact(at, target, key, npc.generation,
                       100 + secrets.randbelow(20), melee_percent=percent, knockdown=knockdown))

    def _method_jump(self, session, pending, combat, index):
        actor = self.world_scene.player_auto_ids[session.character_id]
        if pending.skill_id in SELF_SKILLS or pending.skill_id in HEAL_SKILLS or pending.aim is not None:
            packet = bytearray(pending.packet)
            packet[8] = 0x80 | index
            pending.packet = bytes(packet)
        else:
            _, pending.packet = combat.action_packets(session.position_xyz, actor, pending.target,
                                                       pending.skill_id, 0x80 | index)
        self._broadcast_trial_start(session, pending)
        session.action_seed, session.yaw = struct.unpack_from("<IH", pending.packet, 9)

    def _advance_sword(self, session, pending, combat, now, recipient=None):
        key = pending.skill_id
        skill = combat.skills[key]
        target = pending.target
        npc = combat.crystals.get(target)
        rank = read_player_skills(session.saved_entry_blob)[key]
        methods = combat.sword_methods[key]
        age = round((now - pending.cost_at) / STEP_SECONDS, 6)
        if pending.origin is None:
            pending.origin = tuple(session.position_xyz)
            if key == DASH_SKILL:
                self._grant_sword_buff(session, combat, combat.dash_group, now)
            if key in (3019, 3089):
                pending.sword_cost = session.sword_state[0] - 63
                if key == 3089 and pending.sword_cost == 3:
                    pending.release_at = pending.cost_at + 20 * STEP_SECONDS
            if key in RUSH_SKILLS:
                self._method_jump(session, pending, combat, 2)
                distance = combat.horizontal_distance(pending.origin, npc)
                self._skill_motion(session, now, distance + combat.metres_per_yard, 0, .4)
        if key in (3019, 3089) and not pending.jump_checked and age >= (1 if key == 3019 else 0):
            self._method_jump(session, pending, combat, (2 if key == 3019 else 0) + pending.sword_cost)
            pending.jump_checked = True
        if key == 3048 and not pending.jump_checked and age >= 1:
            pending.melee_lucky = combat.cast_method_jump(session.action_seed, 2)
            if pending.melee_lucky:
                self._method_jump(session, pending, combat, 3)
            pending.jump_checked = True
        if key == DASH_SKILL and age >= combat.dash_move[0] and not pending.jump_checked:
            self._skill_motion(session, now, combat.horizontal_distance(pending.origin, npc), 0, combat.dash_move[1])
            pending.jump_checked = True
        if key in RUSH_SKILLS:
            # Trigger type 1 samples the moving hit circle every four frames.
            while pending.sword_step < 3 and age >= (pending.sword_step + 1) * 4:
                pending.sword_step += 1
                radius = 3 * combat.metres_per_yard
                direction = math.radians(session.yaw - 270)
                distance = min(pending.sword_step * 4 * .4, math.dist(pending.origin, npc.position) + .25)
                point = (pending.origin[0] + math.cos(direction) * distance, pending.origin[1],
                         pending.origin[2] - math.sin(direction) * distance)
                for other in self._area_targets(session, combat, point, radius):
                    if other not in pending.sword_targets and len(pending.sword_targets) < int(methods[2][11]):
                        self._sword_hit(session, combat, other, key, now, 100, int(methods[2][17]) * STEP_SECONDS)
                        pending.sword_targets.add(other)
        if now + 1e-8 < pending.release_at:
            return
        if not pending.melee_hits:
            change = -pending.sword_cost if pending.sword_cost else skill.sword_gain
            self._gain_sword(session, change)
            pending.melee_hits = 1
        if key == ARRAY_SKILL:
            if age < 27:
                return
            if not pending.sword_step:
                session.sword_fields.append([pending.origin, pending.cost_at + 27 * STEP_SECONDS, 0])
                pending.sword_step = 1
            if age < 31:
                return
            self._skill_motion(session, now, 12 * combat.metres_per_yard, 180, .4)
        elif key == 3089:
            if age < 20:
                return
            group = (12137, 12142, 12147)[rank - 1] + pending.sword_cost - 1
            self._grant_sword_buff(session, combat, group, now)
        elif key == 3014:
            self._grant_sword_buff(session, combat, 73, now)
        elif key == 3017:
            # 20006 is a hit trigger. The simultaneous sword cost is an
            # independent method event, including on a miss or a clean target.
            if combat.in_ground_range(session.saved_entry_blob, session.position_xyz, recipient, skill.contact_reach):
                combat.hit_dispels[key].apply(combat, recipient.peer.timed_buffs)
        elif key in (3011, 3012):
            group = 12100 + rank if key == 3011 else 2141
            session.grant_npc_effect(combat, npc, group, now, combat.sword_states[group][0])
            fight = combat.sentry_fights.get(target)
            if fight:
                self._interrupt_sentry(combat, npc, fight, now, stop=True)
        elif key == 3050:
            fight = combat.sentry_fights.get(target)
            ident = session.character_id, session.client_id
            if fight and ident in fight.targets:
                delta = int(combat.manager.table(209).row(key).cells[16 + 13 * (rank - 1)])
                fight.targets[ident] = max(0, fight.targets[ident] + delta)
        elif key == 3019:
            branch = methods[2 + pending.sword_cost]
            self._sword_hit(session, combat, target, key, now, int(branch[32]), int(branch[17]) * STEP_SECONDS)
        elif key == 3010:
            self._sword_hit(session, combat, target, key, now, 100)
        elif key == 3048:
            if pending.melee_lucky and age < 12:
                return
            for offset in (-20, -10, 0, 10, 20):
                angle = math.radians(session.yaw + offset - 270)
                hits = []
                for other in self._area_targets(session, combat, pending.origin, 30 * combat.metres_per_yard):
                    other_npc = combat.crystals[other]
                    dx = other_npc.position[0] - pending.origin[0]
                    dz = other_npc.position[2] - pending.origin[2]
                    along = dx * math.cos(angle) - dz * math.sin(angle)
                    across = abs(dx * math.sin(angle) + dz * math.cos(angle))
                    if along >= 0 and across <= other_npc.size + combat.metres_per_yard:
                        hits.append((along, other))
                if hits:
                    along, other = min(hits)
                    self._sword_hit(session, combat, other, key, now + along / .3 * STEP_SECONDS, 100)
        elif key == 3068:
            if pending.sword_step == 0:
                session.grant_npc_effect(combat, npc, 2141, now, combat.sword_states[2141][0])
                pending.sword_step = 1
            if age < 49:
                return
            if pending.sword_step == 1:
                self._sword_hit(session, combat, target, key, now, 100, 2)
                pending.sword_step = 2
            if age < 76:
                return
            delay = combat.horizontal_distance(session.position_xyz, npc) / .3 * STEP_SECONDS
            self._sword_hit(session, combat, target, key, now + delay, 150)
        elif key == DASH_SKILL:
            probe_step, radius = combat.dash_probe
            if age < probe_step:
                return
            nearby = self._area_targets(session, combat, session.position_xyz, radius)
            if not pending.dash_branch:
                pending.dash_branch = 2 if len(nearby) == 1 else 1
            steps, limit, percent = combat.dash_branches[pending.dash_branch]
            if age < steps[0]:
                return
            if pending.sword_step == 0 and pending.dash_branch == 2:
                self._method_jump(session, pending, combat, 2)
            while pending.sword_step < len(steps) and age >= steps[pending.sword_step]:
                targets = nearby if limit > 1 else [other for other in nearby if other == target]
                for other in targets[:limit]:
                    self._sword_hit(session, combat, other, key, now, percent)
                pending.sword_step += 1
            if age < skill.repeat_delay / STEP_SECONDS:
                return
            session.trial_repeat = (3001, target)
            self._method_jump(session, pending, combat, 3)
        pending.end_at = max(now, pending.start_at + skill.repeat_delay)

    def _warrior_support(self, session, combat, pending, now):
        skill = combat.skills[pending.skill_id]
        key = pending.skill_id
        save = session.saved_entry_blob
        rank = read_player_skills(save)[key]
        if key == 2011:
            maximum = combat._vital_limits(save, read_player_attributes(save), session.timed_buffs)[1]
            result = combat.restore_health(save, 0, maximum, recipient_states=session.timed_buffs)
            if not self._deliver_heal(session, session, self.world_scene.player_auto_ids[session.character_id], result):
                return
        elif key == WAR_CRY:
            session.timed_buffs.pop(12003, None)
        elif key in (2010, 2012):
            buff = combat.warrior_effects[key, rank]
            replace_effect(combat, session.timed_buffs, buff)
            self._grant_player_effect(session, combat, buff.group, now, buff.duration)
        else:
            targets = ([pending.target] if key in (2007, 2029) else
                       self._area_targets(session, combat, session.position_xyz, skill.contact_reach)[:skill.target_limit])
            for target in targets:
                npc = combat.crystals[target]
                if not combat.in_ground_range(save, session.position_xyz, npc, skill.contact_reach):
                    continue
                buff = combat.warrior_effects[key, rank]
                previous = npc.effects.copy() if buff.group == TAUNT else None
                replace_effect(combat, npc.effects, buff)
                granted = session.grant_npc_effect(combat, npc, buff.group, now, buff.duration)
                if not granted and previous is not None:
                    npc.effects.update(previous)
                if npc.sentry:
                    fight = self._ensure_sentry_fight(combat, target)
                    owner = session.character_id, session.client_id
                    if not fight.targets:
                        self._broadcast_npc_action(target, encode_fight_status(target, True))
                    threat = combat.extra_threat.get((key, rank), 0)
                    fight.targets[owner] = fight.targets.get(owner, 0) + threat
                    if buff.group == TAUNT:
                        if granted:
                            fight.taunt = owner
                            fight.taunt_group = buff.group
                        fight.targets[owner] = max(fight.targets.values())
                        self._interrupt_sentry(combat, npc, fight, now, stop=True)
                self._record_combat_hit(session, npc, target, npc.generation, now, {})
        pending.end_at = max(now, pending.start_at + skill.repeat_delay)

    def _advance_prison_strike(self, session, pending, combat, npc, now):
        first, second, speed, dash, run, slam = combat.prison_steps
        skill = combat.skills[pending.skill_id]
        age = now - pending.start_at

        def strike(stage, delay=0):
            session.trial_impacts.append(TrialImpact(
                now + delay, pending.target, pending.skill_id, pending.generation, 100 + secrets.randbelow(20),
                melee_percent=100 if stage == 3 else 80, knockdown=skill.knockdown if stage == 3 else 0, stage=stage))

        if pending.melee_hits == 0 and age >= first:
            strike(1)
            pending.melee_hits = 1
        if pending.melee_hits == 1 and age >= second:
            distance = combat.horizontal_distance(session.position_xyz, npc)
            strike(2, max(1, int(as_f32(distance) / speed)) * STEP_SECONDS)
            pending.melee_hits = 2
        if pending.melee_hits == 2 and age >= dash:
            self._skill_motion(session, now, combat.horizontal_distance(session.position_xyz, npc), 0, run)
            pending.melee_hits = 3
        if age >= slam:
            if combat.in_ground_range(session.saved_entry_blob, session.position_xyz, npc, 5 * combat.metres_per_yard):
                strike(3)
            pending.end_at = pending.start_at + skill.repeat_delay

    def _advance_mirror(self, session, pending, combat, npc, now):
        key = pending.skill_id
        skill = combat.skills[key]
        if key in MIRROR_BUFFS:
            if now < pending.release_at:
                return
            peer = npc.peer if key == 4038 else session
            rank = read_player_skills(session.saved_entry_blob)[key]
            effect = combat.mirror_effects[key, rank]
            replace_effect(combat, peer.timed_buffs, effect)
            self._grant_player_effect(peer, combat, effect.group, now, effect.duration)
            if key == 4041:
                self._grant_shield(session, combat, effect.group)
            pending.end_at = pending.start_at + skill.repeat_delay
            return
        if not pending.jump_checked:
            mirror = 7001 in session.timed_buffs
            gate, chance, _, _, _ = combat.mirror_shots[key, False, mirror]
            pending.lucky = bool(chance and combat.cast_method_jump(session.action_seed, chance))
            if pending.lucky:
                self._method_jump(session, pending, combat, gate)
            _, _, branch, power, times = combat.mirror_shots[key, pending.lucky, mirror]
            if branch:
                self._method_jump(session, pending, combat, branch)
            pending.jump_checked = True
            pending.spell_percent = power
            pending.mirror_times = times
        while pending.melee_hits < len(pending.mirror_times):
            due = pending.cost_at + pending.mirror_times[pending.melee_hits] - skill.cost_delay
            if now + 1e-8 < due:
                return
            pending.melee_hits += 1
            origin = tuple(session.position_xyz)
            if key in MIRROR_AREA:
                targets = self._area_targets(session, combat, origin, skill.contact_reach)
                for target in targets[:skill.target_limit]:
                    session.trial_impacts.append(TrialImpact(
                        now, target, key, combat.crystals[target].generation, 100 + secrets.randbelow(20),
                        spell_percent=pending.spell_percent, knockdown=skill.knockdown, lucky=self._lucky_number(pending, combat, now)))
            elif key in (4006, 4035):
                # Aim along the exact release vector, without rounding to a whole degree.
                dx, dz = npc.position[0] - origin[0], npc.position[2] - origin[2]
                length = math.hypot(dx, dz)
                angle = math.radians(session.yaw - 270)
                direction = (dx/length, dz/length) if length else (math.cos(angle), -math.sin(angle))
                locked = (pending.target, npc.generation)
                session.method_units.append(LineShot(key, origin, direction, now, self._lucky_number(pending, combat, due),
                                                     combat.line_shots[key, False], pending.spell_percent,
                                                     locked_target=locked))
            elif key == 4101:
                session.method_units.append(ThunderSeed(pending.target, npc.generation, now + combat.thunder_seed[0],
                                                       pending.spell_percent))
            else:
                spec = combat.units[key][0]
                session.method_units.append(ActiveUnit(key, spec, tuple(npc.position), now, 0, 0,
                                                       pending.spell_percent, lucky=self._lucky_number(pending, combat, now)))
        pending.end_at = max(now, pending.start_at + skill.repeat_delay)

    def _burst_seed(self, session, combat, seed, now):
        if now < seed.at:
            return
        session.method_units.remove(seed)
        npc = combat.crystals.get(seed.target)
        if not npc or not npc.health or npc.generation != seed.generation:
            return
        _, radius, delay, percent = combat.thunder_seed
        targets = self._area_targets(session, combat, npc.position, radius)
        for target in targets[:combat.skills[4101].target_limit]:
            other = combat.crystals[target]
            session.trial_impacts.append(TrialImpact(
                seed.at, target, 4101, other.generation, 100 + secrets.randbelow(20), spell_percent=seed.power))
            if not seed.phase:
                session.method_units.append(ThunderSeed(target, other.generation, seed.at+delay, percent, 1))

    def _advance_wind(self, session, pending, combat, npc, now):
        key = pending.skill_id
        skill = combat.skills[key]
        if key in combat.wind_marks and not pending.jump_checked:
            gate, chance, _, _ = combat.wind_choices[key, False]
            alternate = (any(k == 4073 and cycle.until > now for (k, _), cycle in npc.cycles.items())
                         if key == 4077 else chance and combat.cast_method_jump(session.action_seed, chance))
            if alternate:
                if key == 4077:
                    pending.critical_branch = 1
                self._method_jump(session, pending, combat, gate)
            pending.wind_boost = session.seal_group == 7503 or any(
                e.group in session.timed_buffs for e in combat.wind_burst.values())
            if pending.wind_boost:
                _, _, branch, pending.spell_percent = combat.wind_choices[key, bool(alternate)]
                self._method_jump(session, pending, combat, branch)
            pending.seal_at = pending.start_at + combat.wind_marks[key][int(pending.wind_boost)]
            pending.jump_checked = True
        if pending.seal_at is not None and now >= pending.seal_at:
            if pending.wind_boost:
                if session.seal_group == 7503:
                    session.seal_group = 0
            else:
                chain = combat.skills[4071].seals
                index = min(chain.stacks(session.seal_group), len(chain.groups) - 1)
                session.seal_group = chain.groups[index]
                session.seal_serial = self._state_slot(session)
                session.seal_until = now + chain.durations[index]
            pending.seal_at = None
        if now < pending.release_at:
            return
        origin = tuple(session.position_xyz)
        if key == 4082:
            state = combat.wind_burst[read_player_skills(session.saved_entry_blob)[key]]
            replace_effect(combat, session.timed_buffs, state)
            self._grant_player_effect(session, combat, state.group, now, state.duration)
        elif key == 4102:
            delay, _ = combat.wind_trap
            session.method_units.append(WindTrap(tuple(npc.position), now + delay, pending.wind_boost))
        elif key in (4067, 4070):
            spread, count = combat.wind_spread if key == 4070 else (0, 1)
            # All three child units share one method's target and hit limits.
            shared_hits = set()
            for i in range(count):
                angle = math.radians(session.yaw - 270 + spread * (i - (count-1)/2))
                session.method_units.append(LineShot(key, origin, (math.cos(angle), -math.sin(angle)), now, False,
                                                     combat.line_shots[key, False], pending.spell_percent,
                                                     boosted=pending.wind_boost, hits=shared_hits))
        else:
            count, period = {4069: combat.storm_pulses, 4076: combat.frost_pulses}.get(key, (1, 0))
            shapes = combat.wind_hits[key]
            while pending.melee_hits < count and now >= pending.release_at:
                targets = [pending.target] if key in (4064, 4077) else self._area_targets(
                    session, combat, origin, max(radius for radius, arc in shapes))
                remaining = skill.target_limit
                for target in targets:
                    enemy = combat.crystals[target]
                    if not any(in_arc(origin, enemy.position, session.yaw, arc) and combat.in_ground_range(
                            session.saved_entry_blob, origin, enemy, radius) for radius, arc in shapes):
                        continue
                    session.trial_impacts.append(TrialImpact(
                        pending.release_at, target, key, enemy.generation, 100 + secrets.randbelow(20),
                        spell_percent=pending.spell_percent, boosted=pending.wind_boost,
                        critical_branch=pending.critical_branch))
                    remaining -= 1
                    if not remaining:
                        break
                pending.melee_hits += 1
                pending.release_at += period
            if pending.melee_hits < count:
                return
        pending.end_at = max(now, pending.start_at + skill.repeat_delay)

    def _scroll_release(self, session, pending, combat, npc, now):
        key = pending.skill_id
        skill = combat.skills[key]
        if key in (2020, 3105):
            volley = combat.claw_volley[int(pending.lucky)] if key == 2020 else combat.ring_volley
            while pending.melee_hits < len(volley) and now >= pending.release_at:
                if combat.in_cast_range(session.saved_entry_blob, session.position_xyz, npc, skill):
                    arrival = pending.release_at + combat.travel_delay(session.position_xyz, npc, skill)
                    session.trial_impacts.append(TrialImpact(
                        arrival, pending.target, key, npc.generation, 100 + secrets.randbelow(20),
                        lucky=self._lucky_number(pending, combat, pending.release_at)))
                pending.melee_hits += 1
                if pending.melee_hits < len(volley):
                    pending.release_at = pending.cost_at + volley[pending.melee_hits] * STEP_SECONDS
            if pending.melee_hits < len(volley):
                return
        elif key == 2024:
            self._start_regeneration(session, combat, session, key, now)
        elif key == 2026:
            if combat.in_ground_range(session.saved_entry_blob, session.position_xyz, npc, skill.contact_reach):
                session.trial_impacts.append(TrialImpact(now, pending.target, key, npc.generation))
        elif key == 2027:
            session.method_units.append(GhostField(tuple(session.position_xyz), now))
        elif key == 2036:
            if not self._change_rage(session, combat.blood_gain):
                return
        pending.end_at = max(now, pending.start_at + skill.repeat_delay)

    def _advance_ghost_field(self, session, combat, unit, now):
        while unit.next_step < len(combat.ghost_steps):
            delay, radius, limit, pulse = combat.ghost_steps[unit.next_step]
            due = unit.started + delay
            if due > now:
                return
            origin = session.position_xyz if pulse else unit.origin
            for target in self._area_targets(session, combat, origin, radius)[:limit]:
                session.trial_impacts.append(TrialImpact(
                    due, target, 2027, combat.crystals[target].generation, 100 + secrets.randbelow(20),
                    stage=pulse))
            unit.next_step += 1
        session.method_units.remove(unit)

    @staticmethod
    def _release_player_area(session, combat, pending, now):
        """The method owns its distinct-target and repeat counts across every probe."""
        key = pending.skill_id
        skill = combat.skills[key]
        if pending.area_cast is None:
            action = combat.player_areas[key]
            pending.area_cast = action.start(pending.release_at - action.timing.releases[0])
        cast = pending.area_cast
        candidates = {i: npc for i, npc in combat.crystals.items() if session.preview_visible.get(i) == "npc"}

        def in_range(npc, radius):
            return combat.in_ground_range(session.saved_entry_blob, session.position_xyz, npc, radius)

        def accept(index, at, event, lock):
            target, generation = lock
            session.trial_impacts.append(TrialImpact(
                at, target, key, generation, 100 + secrets.randbelow(20), knockdown=skill.knockdown))
            return True

        if cast.advance(now + 1e-8, session.position_xyz, session.yaw, candidates, accept, in_range=in_range,
                        scope_at=self._scope_reader(session)):
            pending.end_at = max(now, pending.start_at + skill.repeat_delay - pending.cast_skip)
        else:
            pending.release_at = cast.times.releases[cast.cursor]

    def _fire_release(self, session, combat, pending, npc, now):
        key = pending.skill_id
        skill = combat.skills[key]
        rank = read_player_skills(session.saved_entry_blob)[key]
        if key in (4008, 4011, 4028, 4062):
            if key == 4011:
                stages = [chain for chain in combat.fire_layers.values()
                          if any(e.group in session.timed_buffs for e in chain)]
                if not stages:
                    self._interrupt_trial_cast(session)
                    return True
                chain, = stages
                index = next(i for i, e in enumerate(chain) if e.group in session.timed_buffs)
                del session.timed_buffs[chain[index].group]
                if index:
                    self._set_timed_buff(session, chain[index-1].group, math.inf)
            if key in (4008, 4062):
                chain = combat.fire_layers[rank] if key == 4008 else combat.tiger_layers
                index = next((i for i, e in enumerate(chain) if e.group in session.timed_buffs), -1)
                effect = chain[min(index + 1, len(chain) - 1)]
            else:
                effect = combat.fire_effects[key, rank]
            replace_effect(combat, session.timed_buffs, effect)
            self._grant_player_effect(session, combat, effect.group, now, effect.duration if effect.duration >= 0 else math.inf)
            if key == 4062:
                return False
        elif key == 4100:
            nearby = self._area_targets(session, combat, npc.position, combat.meteor_radius)
            single = len(nearby) == 1
            if single:
                self._method_jump(session, pending, combat, 5)
            spec, power = combat.meteors[int(single)]
            session.method_units.append(ActiveUnit(key, spec, tuple(npc.position), now,
                                                   pending.target if single else 0, npc.generation, power))
        else:
            return False
        pending.end_at = max(now, pending.start_at + skill.repeat_delay - pending.cast_skip)
        return True

    def _advance_charge(self, session, pending, combat, crystal, now):
        skill = combat.skills[pending.skill_id]
        move = combat.charges[pending.skill_id]
        # Cost processing can slip a poll. Release ticks already use the adjusted
        # cost time, so keep the last contact frame on that same timeline.
        finish = pending.cost_at + (skill.repeat_delay - skill.cost_delay)
        if pending.origin is None and now >= pending.cost_at + move.start:
            pending.origin = tuple(session.position_xyz)
            distance = combat.horizontal_distance(pending.origin, crystal)
            self._skill_motion(session, now, max(0, distance + move.offset), 0, move.speed)
        if not move.period:
            return False
        # Event type 1 checks contact repeatedly, capped by the method's hit count.
        if now >= pending.release_at:
            if combat.in_ground_range(session.saved_entry_blob, session.position_xyz, crystal, skill.contact_reach):
                session.trial_impacts.append(TrialImpact(
                    now, pending.target, pending.skill_id, crystal.generation, 100 + secrets.randbelow(20)))
                pending.end_at = finish
            else:
                pending.release_at += move.period
                if pending.release_at > finish + 1e-6:
                    pending.end_at = finish
        return True

    @staticmethod
    def _has_cast_window(session):
        sender = session.senders[0]
        return nt.seq_distance(sender.next_sequence, sender.base) + 4 <= sender.window

    def _handoff_trial_cast(self, session, pending):
        # Do not consume the single buffered input until its start can be sent.
        # Retry on a later poll, including target and payment validation.
        if not self._has_cast_window(session):
            return
        session.pending_trial_cast = None
        session.trial_repeat = None
        self._start_trial_cast(session, pending.next_skill_task)

    def _advance_trial_cast(self, session, combat, now):
        pending = session.pending_trial_cast
        if pending and pending.ride is not session.ride:
            self._interrupt_trial_cast(session)
            return
        if pending is not None and pending.sword_gain_at is not None and now >= pending.sword_gain_at:
            self._gain_sword(session, combat.skills[pending.skill_id].sword_gain or 1)
            pending.sword_gain_at = None
        buffered = pending.next_skill_task if pending else None
        if pending and pending.started and pending.dispels:
            deadline = pending.end_at
            if buffered and buffered.at is not None:
                deadline = min(deadline, buffered.at) if deadline is not None else buffered.at
            ending = deadline is not None and deadline <= now + 1e-8
            pending.dispels.advance(combat, session.timed_buffs, deadline if ending else now, handoff=ending)
        if buffered is not None and buffered.at is not None:
            boundary = buffered.at
            if pending.end_at is not None:
                boundary = min(boundary, pending.end_at)
            if now + 1e-8 >= boundary:
                # A late poll can cross both release and recovery. Finish events
                # inside the current method only, never enter its next method.
                if pending.end_at is None:
                    self._advance_current_cast(session, combat, boundary - 1e-6)
                    if session.pending_trial_cast is not pending or pending.next_skill_task is not buffered:
                        return
                self._handoff_trial_cast(session, pending)
                return
            if pending.end_at is not None:
                return
        self._advance_current_cast(session, combat, now)

    def _advance_current_cast(self, session, combat, now):
        pending = session.pending_trial_cast
        if (pending is not None and pending.skill_id not in SELF_SKILLS
                and not (pending.paid and pending.skill_id in RUSH_SKILLS)):
            crystal = pending.aim or self._trial_target(session, combat, pending.skill_id, pending.target)
            if crystal is None or (pending.generation is not None and pending.generation != crystal.generation):
                self._interrupt_trial_cast(session)
                return
        if pending is not None and pending.end_at is not None and pending.skill_id not in MELEE_BASICS:
            if now + 1e-8 < pending.end_at:
                return
            contact = getattr(combat, "ride_contacts", {}).get(pending.skill_id)
            outside = (contact and contact.repeat_range is not None and session.trial_repeat
                       and not combat.in_ground_range(session.saved_entry_blob, session.position_xyz, crystal,
                                                      contact.repeat_range))
            branch = getattr(combat, "ride_branches", {}).get(pending.skill_id)
            if outside and branch and pending.critical_branch == branch.first.action.slot and crystal.health:
                # A failed type 7 exit does not replace the task. The next
                # method runs naturally, without a new seed, cooldown or start.
                pending.select_contact(branch.last.action, pending.end_at)
            else:
                if outside:
                    session.trial_repeat = None
                session.pending_trial_cast = pending = None
        if pending is None:
            repeat = session.trial_repeat
            if repeat is None:
                return
            skill_id, target = repeat
            if combat.skills[skill_id].cooldown_group in session.trial_cooldowns:
                return
            enemy = combat.crystals.get(target)
            if (enemy is None or not enemy.health or session.preview_visible.get(target) != "npc"
                    or any(g in enemy.effects for g in (48, 91, 102, 2141, 7526))
                    or any(12101 <= g <= 12105 for g in enemy.effects)):
                session.trial_repeat = None
                return
            if not self._begin_trial_cast(session, {"skill_id": skill_id, "target_id": target}, now, repeat=True):
                session.trial_repeat = None
                return
            pending = session.pending_trial_cast
        sender = session.senders[0]
        crystal = pending.aim or self._trial_target(session, combat, pending.skill_id, pending.target)
        skill = combat.skills[pending.skill_id]
        if (pending.skill_id not in SELF_SKILLS and pending.skill_id not in REVIVE_SKILLS
                and (crystal is None or (crystal.health <= 0) != (pending.skill_id == 5006))
                and not (pending.paid and pending.skill_id in RUSH_SKILLS)):
            self._interrupt_trial_cast(session)
            return
        if not pending.announced:
            if now + 1e-8 < pending.announce_at or nt.seq_distance(sender.next_sequence, sender.base) + 3 > sender.window:
                return
            if pending.facing:
                self._queue_world_preview(session, pending.facing)
            if skill.cooldown_group:
                session.trial_cooldowns[skill.cooldown_group] = now + skill.cooldown
                self._queue_world_preview(session, struct.pack("<BBB H II", 0x71, 0xBF, 1, skill.cooldown_group,
                                                               skill.cooldown, skill.cooldown))
            pending.announced = True
        if not pending.started:
            if now + 1e-8 < pending.start_at or nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                return
            delay = now - pending.start_at
            pending.start_at = now
            pending.cost_at += delay
            pending.release_at += delay
            branch = getattr(combat, "ride_branches", {}).get(pending.skill_id)
            if branch and pending.contact_end_at is None:
                fresh, = struct.unpack_from("<I", pending.packet, 9)
                action, start, seed = branch.start(session.action_seed, fresh, now)
                pending.select_contact(action, start)
                mode = action.slot if action.slot == branch.jump.destination else 0
                pending.packet = pending.packet[:8] + struct.pack("<BI", mode, seed) + pending.packet[13:]
                if mode:
                    pending.start_at = pending.cost_at = start
                    return
            elif pending.contact_end_at is not None:
                pending.contact_end_at += delay
            self._broadcast_trial_start(session, pending)
            session.action_seed, session.yaw = struct.unpack_from("<IH", pending.packet, 9)
            pending.started = True
            pending.entry_jump = (pending.skill_id in (5009, 5016, 5042, 5036)
                                  or pending.skill_id == 5007 and bool(stance(combat, session)))
            if pending.skill_id == 4004:
                guard = combat.mirror_guard
                self._grant_player_effect(session, combat, guard.group, now, guard.duration)
            if pending.skill_id == 4069:
                save = session.saved_entry_blob
                maximum, stamina = combat._vital_limits(save, read_player_attributes(save), session.timed_buffs)
                result = combat.restore_health(save, maximum//5, stamina//5, recipient_states=session.timed_buffs)
                if self._deliver_heal(session, session, self.world_scene.player_auto_ids[session.character_id], result):
                    self._grant_player_effect(session, combat, combat.storm_effect.group, now, combat.storm_effect.duration)
            if pending.skill_id in SOLDIER_BUFFS and session.soldier is not None:
                pending.soldier_actor = session.soldier.actor
                pending.entry_jump = True
            elif pending.skill_id in SUMMON_SKILLS and combat.fast_effect.group in session.timed_buffs:
                pending.cast_skip = combat.fast_summons[pending.skill_id]
                pending.cost_at -= pending.cast_skip
                pending.release_at -= pending.cast_skip
                pending.entry_jump = True
            elif pending.skill_id in (GUIDE, SOLDIER_HEAL) and DIVINATION_FAMILY in crystal.peer.healing_cycles:
                pending.spell_percent = combat.double_heals[pending.skill_id]
                pending.entry_jump = True
            if pending.skill_id in (3002, HOOK, 3004, 3071, SERPENT, 3118, 3119):
                previous = combat.qimen_marks.get(session.seal_group)
                session.seal_group = previous[0] if previous else 13141
                session.seal_serial = self._state_slot(session)
                session.seal_until = now + combat.qimen_marks[session.seal_group][2]
            if skill.melee is not None:
                pending.end_at = now + skill.melee.entry_delay + skill.melee.stages[0].duration
        if pending.entry_jump:
            delay, destination = combat.entry_jumps[pending.skill_id]
            if now + 1e-8 >= pending.start_at + delay:
                if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                    return
                self._method_jump(session, pending, combat, destination)
                pending.entry_jump = False
                if pending.skill_id == 5007:
                    frames, _ = combat.motion_methods[pending.skill_id][destination]
                    pending.end_at = now + frames * STEP_SECONDS
                    return
        if pending.skill_id in getattr(combat, "fast_fire", {}) and not pending.cast_skip:
            delay, branch, skip = combat.fast_fire[pending.skill_id]
            if FIRE_ACTIVATE in session.timed_buffs and now >= pending.start_at + delay:
                pending.cast_skip = skip
                if pending.skill_id in TIGER_SPELLS:
                    pending.cost_at -= skip
                pending.release_at -= skip
                self._method_jump(session, pending, combat, branch)
        if skill.melee is not None:
            self._advance_melee(session, pending, combat, skill.melee, now)
            return
        if pending.skill_id == GUARD_SKILL:
            if not pending.paid and now >= pending.cost_at:
                self._set_guard(session, now if session.guard_since is None else None)
                pending.paid = True
            if now >= pending.release_at:
                session.pending_trial_cast = None
            return
        if skill.fury:
            if not pending.paid and now >= pending.cost_at:
                if not combat.can_cast(session.saved_entry_blob, pending.skill_id):
                    self._interrupt_trial_cast(session)
                    return
                if not self._change_rage(session, skill.fury.immediate):
                    return
                pending.paid = True
            if pending.paid and now >= pending.release_at:
                session.seal_group = skill.fury.group
                session.seal_serial = self._state_slot(session)
                session.seal_until = now + skill.fury.duration
                session.fury_tick = now + skill.fury.interval
                pending.end_at = pending.start_at + skill.fury.animation
            return
        if not pending.paid:
            if now + 1e-8 < pending.cost_at:
                return
            payment = combat.pay_cost(session.saved_entry_blob, pending.skill_id, session.timed_buffs,
                                      ride=session.ride)
            if payment is None:
                self._interrupt_trial_cast(session)
                return
            gain = getattr(combat, "rage_gains", {}).get(pending.skill_id)
            if gain and not self._change_rage(session, gain):
                return
            updated, resource_packet = payment
            if resource_packet is not None:
                if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                    return
                self._checkpoint_trial_save(session, updated)
                self._queue_world_preview(session, resource_packet)
                if skill.resource == 9:
                    self._broadcast_rage(session)
            pending.release_at += now - pending.cost_at
            pending.cost_at = now
            if pending.skill_id == SWORD_SKILL:
                pending.sword_gain_at = pending.release_at
            elif skill.sword_gain and pending.skill_id not in getattr(combat, "sword_methods", {}):
                pending.sword_gain_at = pending.cost_at + (skill.gain_delay - skill.cost_delay)
            pending.paid = True
            if pending.skill_id in (5002, 5043, 5044) and stance(combat, session):
                self._method_jump(session, pending, combat, 3 if pending.skill_id == 5044 else 6)
                pending.jump_checked = True
                pending.spell_percent = 50
                if pending.skill_id != 5044:
                    pending.release_at -= STEP_SECONDS
            if pending.skill_id == 2036:
                chain = combat.bloodlust[read_player_skills(session.saved_entry_blob)[2036]]
                current = next((i for i, e in enumerate(chain) if e.group in session.timed_buffs), -1)
                if current >= 0:
                    del session.timed_buffs[chain[current].group]
                effect = chain[min(current+1, len(chain)-1)]
                self._grant_player_effect(session, combat, effect.group, now, effect.duration)
            if pending.skill_id == 2022:
                self._method_jump(session, pending, combat, 3)
            if pending.skill_id == 2062:
                attrs = read_player_attributes(session.saved_entry_blob)
                maximum = combat._vital_limits(session.saved_entry_blob, attrs, session.timed_buffs)[0]
                for threshold, branch, percent in combat.soul_power:
                    if attrs[7] * 100 < threshold * maximum:
                        pending.physical_percent = percent
                        self._method_jump(session, pending, combat, branch)
                        break
            if pending.skill_id == 5028 and any(k == 5048 and cycle.until > now
                                                    for (k, _), cycle in crystal.cycles.items()):
                pending.critical_branch = 1
                self._method_jump(session, pending, combat, 3)
            if pending.skill_id == 3099 and combat.bone_mark in crystal.effects:
                pending.critical_branch = 1
                pending.bone_branch = True
                self._method_jump(session, pending, combat, 5)
            if pending.skill_id == SERPENT:
                rank = read_player_skills(session.saved_entry_blob)[SERPENT]
                buff = combat.serpent_states[rank]
                replace_effect(combat, session.timed_buffs, buff)
                self._grant_player_effect(session, combat, buff.group, now, buff.duration)
            if pending.skill_id == 2056:
                rank = read_player_skills(session.saved_entry_blob)[2056]
                effect = combat.ranged_effects[2056, rank]
                self._grant_player_effect(session, combat, effect.group, now, effect.duration)
        if pending.skill_id == ESCAPE:
            self._advance_escape(session, pending, combat, now)
            return
        if pending.skill_id in (*MIRROR_ATTACKS, *MIRROR_BUFFS, 4010, 4012):
            self._advance_mirror(session, pending, combat, crystal, now)
            return
        if pending.skill_id in WIND_ACTIONS:
            self._advance_wind(session, pending, combat, crystal, now)
            return
        if pending.skill_id == 3124 and not pending.jump_checked and now >= pending.start_at + combat.full_mark:
            self._add_ring_mark(session, combat, now, full=True)
            pending.jump_checked = True
        if pending.skill_id in (DETONATE, KING_STRIKE):
            if now >= pending.release_at:
                self._order_soldier(session, combat, pending, now)
            return
        if pending.skill_id in SOLDIER_BUFFS:
            self._advance_soldier_buff(session, pending, combat, now)
            return
        if pending.skill_id in getattr(combat, "series", {}):
            self._advance_series(session, pending, combat, crystal, now)
            return
        if pending.skill_id == 2044:
            self._advance_prison_strike(session, pending, combat, crystal, now)
            return
        if pending.skill_id in DASHES and self._advance_charge(session, pending, combat, crystal, now):
            return
        if pending.skill_id in WARRIOR_SELF or pending.skill_id in (2007, 2029):
            if now >= pending.release_at:
                self._warrior_support(session, combat, pending, now)
            return
        if pending.skill_id in getattr(combat, "sword_methods", {}):
            self._advance_sword(session, pending, combat, now, crystal)
            return
        if (skill.jump_chance or skill.seals) and not pending.jump_checked:
            decision_at = pending.cost_at + (skill.jump_delay - skill.cost_delay if skill.jump_chance else 0)
            if pending.skill_id in (4014, 4094):
                decision_at -= pending.cast_skip
            if now < decision_at:
                return
            chain = skill.seals
            stacks = chain.stacks(session.seal_group) if chain else 0
            base_chance = 2 if pending.bone_branch else skill.jump_chance
            chance = chain.jump_chance(base_chance, stacks) if chain else base_chance
            lucky = bool(chance and combat.cast_method_jump(session.action_seed, chance))
            empowered = bool(chain and chain.empowered_percent and stacks == len(chain.groups))
            if lucky and chain and chain.lucky_trigger is not None:
                empowered = chain.lucky_trigger in session.timed_buffs
            if chain and chain.empowered_percent and any(
                    e.group in session.timed_buffs for e in getattr(combat, "wind_burst", {}).values()):
                empowered = True
            burst = pending.skill_id == BURST_SKILL
            if nt.seq_distance(sender.next_sequence, sender.base) + lucky + empowered + burst > sender.window:
                return
            pending.lucky = lucky
            if pending.skill_id in (3002, 3003, 3118):
                pending.critical_branch = int(lucky)
            jumps = [0x87 if pending.bone_branch else skill.jump_method] if lucky else []
            if burst:
                pending.sword_cost = session.sword_state[0] - 63
                branch, pending.physical_percent, _, _ = combat.burst_branches[lucky, pending.sword_cost]
                jumps.append(branch)
            if lucky:
                pending.release_at += skill.alternate_release_delay - skill.release_delay
            if empowered:
                jumps.append(chain.empowered_methods[int(lucky)])
                pending.spell_percent = chain.lucky_percent if lucky else chain.empowered_percent
                pending.release_at -= chain.skipped_steps * STEP_SECONDS
            if pending.skill_id in TIGER_SPELLS:
                stacks = next((i for i, e in enumerate(combat.tiger_layers, 1) if e.group in session.timed_buffs), 0)
                pending.spell_percent = combat.tiger_power[pending.skill_id][stacks]
                if stacks:
                    jumps.append(0x80 | ((10 if lucky else 5) + stacks))
                decision = pending.dispels.methods[9 if lucky else 4]
                for rule in decision.decision:
                    rule.apply(combat, session.timed_buffs)
            if pending.skill_id == SERPENT and fish_marked(combat, crystal, now):
                jumps.append(0x87 if lucky else 0x84)
                pending.physical_percent, pending.spell_percent = combat.serpent_percent
            for method in jumps:
                actor = self.world_scene.player_auto_ids[session.character_id]
                if pending.skill_id in HEAL_SKILLS or pending.aim is not None:
                    _, pending.packet = combat.target_packets(session.position_xyz, actor, pending.target,
                                                              pending.skill_id, method, crystal, current_yaw=session.yaw)
                else:
                    _, pending.packet = combat.action_packets(session.position_xyz, actor, pending.target,
                                                               pending.skill_id, method)
                self._broadcast_trial_start(session, pending)
                session.action_seed, session.yaw = struct.unpack_from("<IH", pending.packet, 9)
            if chain:
                pending.consume_seal = empowered or (lucky and not chain.empowered_percent)
                steps = chain.consume_step if pending.consume_seal else chain.gain_steps[int(lucky)]
                pending.seal_at = now + (steps + (0 if empowered else chain.skipped_steps)) * STEP_SECONDS
            pending.release_at += now - decision_at
            pending.jump_checked = True
        if pending.seal_at is not None and now >= pending.seal_at:
            if pending.consume_seal:
                if not skill.seals.empowered_percent or session.seal_group == skill.seals.groups[-1]:
                    session.seal_group = 0
            else:
                chain = skill.seals
                index = min(chain.stacks(session.seal_group), len(chain.groups) - 1)
                session.seal_group = chain.groups[index]
                session.seal_serial = self._state_slot(session)
                session.seal_until = now + chain.durations[index]
            pending.seal_at = None
        if pending.sword_gain_at is not None and now >= pending.sword_gain_at:
            self._gain_sword(session, skill.sword_gain or 1)
            pending.sword_gain_at = None
        if now + 1e-8 >= pending.release_at:
            if pending.skill_id in (*SOUL_SELF, *SOUL_CHARMS, *SOUL_AREAS, 5006, 5011, 5016):
                self._release_soul(session, combat, pending, crystal, now)
                return
            if pending.skill_id in BANNERS:
                key = pending.skill_id
                spec = combat.banners[key]
                point = tuple(pending.aim.position if pending.aim else session.position_xyz)
                actor = self._create_summon(session, spec, point)
                self._remove_banner(session)
                session.banner = Banner(actor, key, point, now + spec.duration, now + spec.interval, secrets.randbits(31))
                pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                return
            if pending.skill_id == 5049:
                session.method_units.append(GroundPulse(5049, tuple(pending.aim.position), now + combat.bolt_delay))
                pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                return
            if pending.skill_id in (5026, 5027, 5036):
                peer = session if pending.skill_id == 5036 else crystal.peer
                if skill.contact_reach and not combat.in_ground_range(
                        session.saved_entry_blob, session.position_xyz, crystal, skill.contact_reach):
                    self._interrupt_trial_cast(session)
                    return
                if self._apply_charm(session, combat, pending, peer, now):
                    pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                return
            if pending.skill_id in (5055, 5066):
                arrival = now + combat.travel_delay(session.position_xyz, crystal, skill)
                session.method_units.append(CharmFlight(pending.target, crystal.generation, arrival, pending))
                pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                return
            if pending.skill_id in (3096, 3114, 3124):
                arrival = now + combat.travel_delay(session.position_xyz, crystal, skill)
                session.method_units.append(RingFlight(pending.skill_id, pending.target, crystal.generation, arrival))
                pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                return
            if pending.skill_id == 3102:
                self._ring_leap(session, combat, pending, now)
                return
            if pending.skill_id in (*SCROLL_ACTIONS, 3105):
                self._scroll_release(session, pending, combat, crystal, now)
                return
            if pending.skill_id in getattr(combat, "player_areas", {}):
                self._release_player_area(session, combat, pending, now)
                return
            if pending.skill_id in (4008, 4011, 4028, 4062, 4100):
                if self._fire_release(session, combat, pending, crystal, now):
                    return
            if pending.skill_id in BUFF_METHODS:
                self._apply_practice_buff(session, combat, pending, now)
                return
            if pending.skill_id == 2019:
                arrival = now + combat.travel_delay(session.position_xyz, crystal, skill)
                session.method_units.append(ActiveUnit(2019, combat.explosion, tuple(crystal.position), arrival,
                                                       pending.target, crystal.generation, None))
                pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                return
            if (pending.skill_id, pending.lucky) in getattr(combat, "line_shots", {}):
                origin = tuple(session.position_xyz)
                distance = combat.horizontal_distance(origin, crystal)
                direction = (((crystal.position[0] - origin[0]) / distance, (crystal.position[2] - origin[2]) / distance)
                             if distance else (0.0, 1.0))
                session.method_units.append(LineShot(pending.skill_id, origin, direction, now, pending.lucky,
                                                     combat.line_shots[pending.skill_id, pending.lucky],
                                                     pending.spell_percent, locked_target=(pending.target, crystal.generation)))
                pending.end_at = max(now, pending.start_at + skill.recovery_delay(pending.lucky) - pending.cast_skip)
                return
            if pending.skill_id in getattr(combat, "units", {}):
                spec = combat.units[pending.skill_id][int(pending.lucky)]
                origin = session.position_xyz if spec.placement == 1 or pending.skill_id == 4027 else crystal.position
                travel = combat.travel_delay(session.position_xyz, crystal, skill) if skill.travel_per_step else 0
                session.method_units.append(ActiveUnit(pending.skill_id, spec, tuple(origin), now + travel,
                                                       pending.target, 0 if crystal is None else crystal.generation,
                                                       pending.spell_percent, critical_branch=pending.critical_branch,
                                                       lucky=self._lucky_number(pending, combat, now)))
                pending.end_at = max(now, pending.start_at + skill.recovery_delay(pending.lucky) - pending.cast_skip)
                return
            if pending.skill_id in (SHADOW_SKILL, VIGOUR_SKILL):
                if pending.skill_id == SHADOW_SKILL:
                    rank = read_player_skills(session.saved_entry_blob)[SHADOW_SKILL]
                    state, duration = combat.shadow_states[rank]
                    self._gain_sword(session, -1)
                else:
                    instant, state, duration, interval, _ = combat.vigour
                    if not self._restore_vigour(session, instant):
                        return
                    session.vigour_tick = now + interval
                session.self_group = state
                session.self_serial = self._state_slot(session)
                session.self_since, session.self_until = now, now + duration
                pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                return
            if pending.sword_cost:
                self._gain_sword(session, -pending.sword_cost)
            if pending.skill_id == DODGE_SKILL:
                session.dodge_from, session.dodge_until = now, now + combat.dodge_immunity
                self._skill_motion(session, now, combat.dodge_distance, combat.dodge_angle, combat.dodge_speed)
                pending.end_at = now + combat.dodge_duration
                return
            if pending.skill_id in (CHARGE_SKILL, RESONANCE_SKILL):
                if pending.skill_id == RESONANCE_SKILL:
                    duration, interval = combat.resonance
                    session.seal_group = 75
                    session.seal_serial = self._state_slot(session)
                    session.seal_until = now + duration
                    session.resonance_tick = now + interval
                pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                return
            if pending.skill_id == WATER_ORB:
                actor = self._create_summon(session, combat.orb)
                self._remove_orb(session)
                session.orb = WaterOrb(actor, tuple(session.position_xyz), now + combat.orb.duration,
                                       now + combat.orb.interval)
                pending.end_at = pending.start_at + skill.repeat_delay
                return
            if pending.skill_id == FAST_SUMMON:
                buff = combat.fast_effect
                self._grant_player_effect(session, combat, buff.group, now, buff.duration)
                pending.end_at = pending.start_at + skill.repeat_delay
                return
            if pending.skill_id in SUMMON_SKILLS:
                self._summon_soldier(session, combat.soldiers[pending.skill_id][0], now, pending.skill_id)
                pending.end_at = pending.start_at + skill.repeat_delay - pending.cast_skip
                return
            if pending.skill_id == DISMISS_SKILL:
                if session.soldier:
                    obj = self.world_scene.refresh_objects[session.soldier.actor]
                    if math.dist(session.position_xyz[::2], obj["position_xz"]) <= skill.reach:
                        self._remove_soldier(session)
                pending.end_at = pending.start_at + skill.repeat_delay
                return
            if skill.contact_reach is not None:
                reach = skill.lucky_reach if pending.lucky and skill.lucky_reach is not None else skill.contact_reach
                arc = skill.lucky_arc if pending.lucky else skill.contact_arc
                if (not combat.in_ground_range(session.saved_entry_blob, session.position_xyz, crystal, reach)
                        or (arc < 180 and abs((world_heading(session.position_xyz, crystal.position)
                                               - session.yaw + 180) % 360 - 180) > arc)):
                    # A missed contact still consumes the current method.
                    pending.end_at = pending.finish_at(skill, now, now)
                    return
                if pending.skill_id in REVIVE_SKILLS:
                    peer = crystal.peer
                    channel = peer.senders[0]
                    if nt.seq_distance(channel.next_sequence, channel.base) >= channel.window:
                        return
                    actor = self.world_scene.player_auto_ids[session.character_id]
                    point = tuple(session.position_xyz)
                    offer = RevivalOffer(actor, point, self.world_scene.preview_navigation_id(point))
                    self._queue_world_preview(peer, encode_scene_ui(2, (1, actor, 0)))
                    peer.revival_offer = offer
                    pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                    return
                if pending.skill_id in REGEN_SKILLS:
                    self._start_regeneration(session, combat, crystal.peer, pending.skill_id, now)
                    pending.end_at = max(now, pending.start_at + skill.repeat_delay)
                    return
                if pending.skill_id in HEAL_SKILLS:
                    self._apply_trial_heal(session, pending, combat, crystal.peer, now)
                    return
                if pending.skill_id == COMMAND_SKILL:
                    unit = combat.soldier
                    session.grant_npc_effect(combat, crystal, unit.mark, now, unit.mark_seconds)
                    if session.soldier is not None and session.soldier.fighting:
                        session.soldier.target = (pending.target, crystal.generation)
                        session.soldier.release = session.soldier.motion = None
                    pending.end_at = pending.start_at + skill.repeat_delay
                    return
                impact_at = now
            elif pending.skill_id == 2002:
                impact_at = now
            else:
                travel = combat.travel_delay(session.position_xyz, crystal, skill)
                contact = getattr(combat, "ride_contacts", {}).get(pending.skill_id)
                if contact and isinstance(contact.action, ProjectileAction):
                    impact_at = contact.action.impact_time(pending.start_at, pending.release_at, travel)
                else:
                    impact_at = now + travel
            targets = [pending.target]
            if pending.skill_id == 2002:
                targets = self._area_targets(session, combat, crystal.position, combat.thunder_radius)[:skill.target_limit]
            elif skill.target_limit > 1:
                origin = session.position_xyz
                others = self._skill_targets(session, combat, origin, radius=skill.contact_reach, ground=True,
                                             yaw=session.yaw, half_angle=skill.contact_arc, exclude=pending.target,
                                             limit=skill.target_limit - 1, by_id=True, allow_overlap=True)
                targets.extend(target for target, _ in others)
            for target in targets:
                luck = 100 + secrets.randbelow(20) if skill.physical_percent or skill.spell_percent else None
                recipient = crystal if target == pending.target else combat.crystals[target]
                session.trial_impacts.append(TrialImpact(
                    impact_at, target, pending.skill_id, recipient.generation, luck,
                    melee_percent=pending.physical_percent, spell_percent=pending.spell_percent,
                    knockdown=skill.lucky_down if pending.lucky and skill.lucky_down else skill.knockdown,
                    launch_height=skill.launch_height, critical_branch=pending.critical_branch,
                    lucky=self._lucky_number(pending, combat, now)))
            # A launched projectile has its own lifetime. Neither contact at
            # point-blank range nor a long flight changes the actor's recovery.
            pending.end_at = pending.finish_at(skill, now, impact_at)

    def _start_regeneration(self, session, combat, recipient, key, now):
        state, amount = combat.regeneration_effect(session.saved_entry_blob, key, session.timed_buffs)
        previous = recipient.healing_cycles.get(state.family)
        if previous:
            if previous.state.priority > state.priority:
                return
            recipient.timed_buffs.pop(previous.state.group, None)
        recipient.healing_cycles[state.family] = HealingCycle(
            state, session.client_id, amount, now + state.interval, state.duration // state.interval)
        self._grant_player_effect(recipient, combat, state.group, now, state.duration)

    def _poll_regeneration(self, recipient, combat, now):
        target = self.world_scene.player_auto_ids[recipient.character_id]
        for family, cycle in tuple(recipient.healing_cycles.items()):
            if cycle.next_tick > now:
                continue
            if not read_player_attributes(recipient.saved_entry_blob).get(7, 0):
                recipient.timed_buffs.pop(cycle.state.group, None)
                del recipient.healing_cycles[family]
                continue
            source = next((p for p in self._combat_viewers(recipient, target)
                           if p.client_id == cycle.caster_id), None)
            while cycle.remaining and cycle.next_tick <= now:
                result = combat.restore_health(recipient.saved_entry_blob, cycle.amount,
                                               hp_bonus=health_bonus(combat, recipient))
                try:
                    if not self._deliver_heal(source, recipient, target, result):
                        break
                except OSError:
                    # Retry this tick without cancelling a different skill in progress.
                    break
                cycle.remaining -= 1
                cycle.next_tick += cycle.state.interval
            if not cycle.remaining:
                del recipient.healing_cycles[family]

    def _apply_trial_heal(self, session, pending, combat, recipient, now):
        if self._direct_heal(combat, session, recipient, pending.target, pending.skill_id, now,
                             pending.heal_roll, percent=pending.spell_percent):
            if pending.skill_id == GUIDE:
                buff = combat.guide_effect
                self._grant_player_effect(recipient, combat, buff.group, now, buff.duration)
            elif pending.skill_id == SOLDIER_HEAL:
                combat.hit_dispels[pending.skill_id].apply(combat, recipient.timed_buffs)
            if pending.skill_id == 5066:
                return True
            delay = combat.skills[pending.skill_id].recovery_delay(pending.lucky)
            if delay:
                pending.end_at = max(now, pending.start_at + delay)
            else:
                session.pending_trial_cast = None
            return True
        return False

    def _deliver_heal(self, session, recipient, target, result, critical=False):
        updated, private, actual, ratio = result
        outgoing = [(recipient, private)]
        if actual:
            health = struct.pack("<BBHBHHHII", 0x71, 0x85, target, 8, ratio, 0, 0, 0, 0)
            for peer in self._combat_viewers(recipient, target):
                if peer is recipient:
                    private.append(health)
                elif peer is not session:
                    outgoing.append((peer, [health]))
            amount = struct.pack("<BBHI", 0x71, 0x91, target, actual)
            if session is recipient:
                private.append(amount + bytes((0x39 + critical,)))
            else:
                private.append(amount + bytes((0x32 + critical,)))
                if session is not None:
                    outgoing.append((session, [health, amount + bytes((0x39 + critical,))]))
        for peer, packets in outgoing:
            sender = peer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                return False
        if updated != recipient.saved_entry_blob:
            self._checkpoint_trial_save(recipient, updated)
        for peer, packets in outgoing:
            for packet in packets:
                self._queue_world_preview(peer, packet)
        return True

    def _advance_melee(self, session, pending, combat, combo, now):
        if pending.next_skill_task and pending.melee_index == 0 and not pending.melee_lucky:
            # Only the entry method was accepted. A delayed handoff must not
            # leak a strike from the first swing that would have followed it.
            if now >= pending.start_at + combo.entry_delay:
                self._handoff_trial_cast(session, pending)
            return
        stage = combo.lucky if pending.melee_lucky else combo.stages[pending.melee_index]
        while pending.melee_hits <= len(stage.extra_hits) and now >= pending.release_at:
            if combat.can_cast(session.saved_entry_blob, pending.skill_id):
                locked = None if stage.area_hit else (pending.target, pending.generation)
                targets = self._skill_targets(session, combat, session.position_xyz, radius=stage.reach,
                                              ground=True, yaw=session.yaw, half_angle=stage.max_angle,
                                              locked=locked, limit=stage.target_limit, by_id=True, allow_overlap=True)
                for target, generation in targets:
                    session.trial_impacts.append(TrialImpact(
                        now, target, pending.skill_id, generation, 100 + secrets.randbelow(20),
                        stage.power_percent, knockdown=stage.knockdown, launch_height=stage.launch_height,
                        lucky=pending.melee_lucky))
            if pending.melee_hits < len(stage.extra_hits):
                pending.release_at = pending.end_at - stage.duration + stage.extra_hits[pending.melee_hits]
            pending.melee_hits += 1
        if pending.next_skill_task is not None:
            # A noninterruptible method runs to its end before the queued cast.
            if pending.melee_lucky:
                replace_at = pending.end_at
            else:
                replace_at = pending.end_at + combo.decision_delay
            if now >= replace_at:
                self._handoff_trial_cast(session, pending)
            return
        if now < pending.end_at:
            return
        if pending.melee_index == len(combo.stages) - 1:
            session.pending_trial_cast = None
            return
        index = pending.melee_index + 1
        if index == len(combo.stages) - 1:
            if now < pending.end_at + combo.decision_delay:
                return
            lucky = combat.cast_method_jump(session.action_seed, combo.lucky_chance)
            if lucky:
                sender = session.senders[0]
                if nt.seq_distance(sender.next_sequence, sender.base) >= sender.window:
                    return
                actor = self.world_scene.player_auto_ids[session.character_id]
                _, pending.packet = combat.action_packets(session.position_xyz, actor, pending.target,
                                                           pending.skill_id, 0x80 | combo.lucky.method)
                self._broadcast_trial_start(session, pending)
                session.action_seed, session.yaw = struct.unpack_from("<IH", pending.packet, 9)
            pending.melee_lucky = lucky
        stage = combo.lucky if pending.melee_lucky else combo.stages[index]
        pending.melee_index = index
        pending.melee_hits = 0
        times = SkillTiming(stage.duration, (stage.hit_delay, *stage.extra_hits)).start(now)
        pending.release_at, pending.end_at = times.releases[0], times.ready_at

    @staticmethod
    def _apply_armor_break(session, combat, crystal, now):
        rank = read_player_skills(session.saved_entry_blob)[3070]
        state = int(combat.manager.table(209).row(3070).cells[15 + 13 * (rank - 1)])
        previous = next((i for i in crystal.effects if 2146 <= i <= 2160), None)
        if previous is not None:
            del crystal.effects[previous]
            if state <= previous < state + 5:
                state = min(previous + 1, state + 4)
        session.grant_npc_effect(combat, crystal, state, now, combat.sword_states[state][0])

    @staticmethod
    def _start_damage_cycle(session, combat, target, crystal, key, now, rank=None):
        if rank is None:
            rank = read_player_skills(session.saved_entry_blob)[key]
        chain = combat.damage_states[key, rank]
        if resists_effect(combat, crystal.effects, chain[0].group, now):
            return
        slot = key, session.character_id
        if key in (2043, 5067, 3090, 3104):
            # These groups have no per-caster flag. Only the new owner may tick.
            for other in tuple(crystal.cycles):
                if other[0] == key and other != slot:
                    if crystal.cycles[other].until > now:
                        crystal.cycles[slot] = crystal.cycles[other]
                    del crystal.cycles[other]
        previous = crystal.cycles.get(slot)
        state = chain[0]
        if previous and previous.until > now and previous.state in chain:
            state = chain[min(chain.index(previous.state) + 1, len(chain) - 1)]
        serial = crystal.next_serial()
        if serial is None:
            return
        power = 0
        if state.scaling:
            source = read_player_attributes(session.saved_entry_blob)
            equipment = flat_equipment_attributes(combat, session.saved_entry_blob)
            if state.source == 2:
                power = player_physical_power(combat, source, equipment, session.timed_buffs)
            else:
                power = primary_stat(combat, session.timed_buffs, 2, source[5] + equipment[2]) // 10
        duration = session.npc_effect_duration(combat, crystal, state.group, now, state.duration)
        cycle = DamageCycle(state, serial, now + duration, state.base + power * state.scaling // 10000)
        crystal.cycles[slot] = cycle
        for second in range(state.interval, duration + 1, state.interval):
            session.trial_impacts.append(TrialImpact(
                now + second, target, key, crystal.generation, periodic=cycle))

    @staticmethod
    def _apply_unit_effect(session, combat, crystal, impact, now):
        if impact.dispel:
            impact.dispel.apply(combat, crystal.effects)
        key = impact.skill_id
        if key in (2004, 3021):
            rank = read_player_skills(session.saved_entry_blob)[key]
            state = int(combat.manager.table(209).row(key).cells[15 + 13 * (rank - 1)])
            groups = combat.electric_states if key == 2004 else combat.fish_states
            current = next((group for group in crystal.effects if group in groups), None)
            if current is not None:
                if key == 2004:
                    first, next_group, _, _ = groups[current]
                    if first > state:
                        return
                    if first == state:
                        state = next_group
                elif current > state:
                    return
                del crystal.effects[current]
            session.grant_npc_effect(combat, crystal, state, now, groups[state][-1])
        if key == 4078:
            slow = combat.skills[key].slow
            session.grant_npc_effect(combat, crystal, slow.group, now, slow.seconds)

    def _sentry_reward_recipient(self, combat, npc, fight, source=None, *, direct=False):
        """Resolve the solo share before applying the reward distance check."""
        if npc.summon:
            return None
        first = fight.first_attacker if fight else None
        peer = None
        if first is not None:
            peer = next((p for p in self.online_by_char_name.values()
                         if p.character_id == first and p.in_world and p.saved_entry_blob), None)
        elif direct:
            # BeHit records the first damaging player before SetDead,
            # including a one-hit kill. A summon is not a player.
            peer = source
        if peer is None and fight:
            # GetFirstAttackPlayer walks the hate list in descending order.
            # Resolve the original actor, not a new session under the same ID.
            online = {(p.character_id, p.client_id): p for p in self.online_by_char_name.values()
                      if p.in_world and p.saved_entry_blob}
            for key in sorted(fight.targets, key=fight.targets.get, reverse=True):
                candidate = online.get(key[:2])
                if candidate is not None and self._sentry_target_point(candidate, key) is not None:
                    peer = candidate
                    break
        if peer is None:
            peer = source
        if peer is None or peer.position_xyz is None:
            return None
        # GetShareList uses table 23/57 directly, with a strict upper bound.
        size = combat.character_size(read_player_attributes(peer.saved_entry_blob)[0])
        distance = as_f32(combat.horizontal_distance(peer.position_xyz, npc))
        gap = as_f32(as_f32(distance - as_f32(size)) - as_f32(npc.size))
        return peer if gap < combat.reward_distance else None

    def _poll_trial_impacts(self, session, combat, now):
        queue = session.trial_impacts
        while queue and queue[0].at <= now + CONTACT_EPSILON:
            impact = queue[0]
            try:
                if not self._resolve_trial_impact(session, combat, impact, now):
                    return  # The sender window is full. Retry this same entry next poll.
            except (LookupError, ValueError, OSError):
                if session.trial_repeat == (impact.skill_id, impact.target):
                    self._interrupt_trial_cast(session, basic_only=True)
            queue.pop_first()

    def _resolve_trial_impact(self, session, combat, impact, now):
        target = impact.target
        if impact.skill_id in REGEN_SKILLS:
            ally = self._trial_target(session, combat, impact.skill_id, target)
            if ally and ally.generation == impact.generation:
                self._start_regeneration(session, combat, ally.peer, impact.skill_id, impact.at)
            return True
        crystal = combat.crystals.get(target)
        if crystal is None or impact.generation != crystal.generation:
            return True
        # Track the shielded primary amount even without a shield. Extra hits
        # and the displayed health delta do not enter the stamina formula.
        shield = crystal.shield_balance(impact.at) or ShieldBalance(0)
        stage = (combat.series[impact.skill_id][impact.stage - 1]
                 if impact.stage and impact.skill_id in getattr(combat, "series", {}) else None)
        if impact.periodic is not None:
            slot = impact.skill_id, session.character_id
            if not crystal.health or crystal.cycles.get(slot) is not impact.periodic:
                return True
            result = combat._settle_hit(session.saved_entry_blob, target, impact.periodic.amount, at=impact.at, shield=shield)
        elif stage:
            if not crystal.health:
                return True
            if stage.physical or stage.spell:
                result = combat.hit(session.saved_entry_blob, target, impact.skill_id, luck=impact.luck, stage=stage,
                                    states=session.timed_buffs, critical=impact.critical, branch=impact.stage, at=impact.at, shield=shield)
            else:
                result = session.saved_entry_blob, crystal.health, [], [], False
        elif impact.skill_id in (2022, 2026, RING_PULL, 4064) or (impact.skill_id == 2027 and impact.stage):
            if not crystal.health:
                return True
            result = session.saved_entry_blob, crystal.health, [], [], False
        elif impact.skill_id in SOUL_STATES:
            if not crystal.health:
                return True
            effect = combat.soul_effects[impact.skill_id, read_player_skills(session.saved_entry_blob)[impact.skill_id]]
            replace_effect(combat, crystal.effects, effect)
            session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
            result = session.saved_entry_blob, crystal.health, [], [], False
        elif impact.skill_id in STATE_ONLY:
            if not crystal.health:
                return True
            rank = read_player_skills(session.saved_entry_blob)[impact.skill_id]
            if impact.skill_id in (5048, 5067):
                self._start_damage_cycle(session, combat, target, crystal, impact.skill_id, now, rank=rank)
            else:
                effect = combat.ranged_effects[impact.skill_id, rank]
                if impact.skill_id == 5046 and any(g > effect.group for g in crystal.effects if g in combat.on_hit_loss):
                    return True
                replace_effect(combat, crystal.effects, effect)
                session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
            result = session.saved_entry_blob, crystal.health, [], [], False
        elif impact.skill_id in (4033, 5008):
            if crystal.health:
                self._start_damage_cycle(session, combat, target, crystal, impact.skill_id, now)
            return True
        elif impact.skill_id in (DETONATE, KING_STRIKE):
            if not crystal.health:
                return True
            result = combat.soldier_order_hit(session.saved_entry_blob, target, impact.skill_id,
                                              impact.soldier_unit, impact.luck, states=impact.source_effects, at=impact.at, shield=shield,
                                              critical=impact.critical)
        elif impact.soldier_actor and impact.skill_id in combat.soldier_skills:
            if not crystal.health or not session.soldier or session.soldier.actor != impact.soldier_actor:
                return True
            if impact.skill_id == 7268:
                result = session.saved_entry_blob, crystal.health, [], [], False
            else:
                result = combat.soldier_order_hit(session.saved_entry_blob, target, impact.skill_id,
                                                  impact.soldier_unit, impact.luck, states=session.soldier.effects, at=impact.at, shield=shield,
                                                  critical=impact.critical)
        elif impact.soldier_marked is not None:
            if not crystal.health or (impact.soldier_actor and (
                    not session.soldier or session.soldier.actor != impact.soldier_actor)):
                return True
            result = combat.soldier_hit(session.saved_entry_blob, target, impact.soldier_marked, impact.luck,
                                        impact.soldier_unit, critical=impact.critical, at=impact.at, shield=shield,
                                        states=session.soldier.effects if impact.soldier_actor else ())
        else:
            key = impact.skill_id
            states = session.timed_buffs
            bonus = 0
            if key in (3001, 3002, HOOK, 3004, 3021, 3061, 3071, 3090, 3118, 3119, SERPENT):
                mark = getattr(combat, "qimen_marks", {}).get(session.seal_group)
                bonus = mark[3] if mark else 0
            penetration = modifier(combat, states, 0, 45)
            if key // 1000 == 3:
                penetration += sum(int(combat.sword_states[g][1][8].split("*")[2])
                                   for g in states if g in PENETRATION_GROUPS and g not in combat.effects_by_group)
            result = combat.hit(session.saved_entry_blob, target, key, luck=impact.luck,
                                melee_percent=impact.melee_percent, spell_percent=impact.spell_percent,
                                penetration=penetration, spell_penetration=modifier(combat, states, 0, 46),
                                output_bonus=bonus, states=states, critical=impact.critical, branch=impact.critical_branch,
                                lucky=impact.lucky, at=impact.at, shield=shield)
        if result is None:
            return True
        updated, health, public, own, has_drop = result
        recipient, redirected = session, []
        direct = not impact.soldier_actor and impact.soldier_marked is None and impact.periodic is None
        if has_drop and not health and crystal.sentry is not None:
            recipient = self._sentry_reward_recipient(
                combat, crystal, combat.sentry_fights.get(target), session, direct=direct)
            if recipient is not session:
                # Only loot moves. Rage and all other attacker feedback
                # remain private to the character who made this contact.
                redirected = [p for p in own if p[:2] == b"\x71\x8d"]
                own = [p for p in own if p[:2] != b"\x71\x8d"]
        absorbed = shield.absorbed if shield and not impact.soldier_actor else ()
        sender = session.senders[0]
        skill = getattr(combat, "skills", {}).get(impact.skill_id)
        shift = getattr(skill, "target_shift", None)
        displacement = None
        if health and impact.periodic is None and shift:
            displacement = self._plan_npc_shift(session, combat, crystal, shift, now, damaged=health < crystal.health)
        # SetDead(1) runs trigger 3 after the death packet. Reserve its
        # slot before rolling the action seed or committing the impact.
        death = crystal.death_action if not health else None
        required = len(absorbed) + len(public) + len(own) + (2 if displacement and displacement[0] else 0)
        required += int(death is not None)
        if nt.seq_distance(sender.next_sequence, sender.base) + required > sender.window:
            return False
        if death is not None:
            public.append(self._direct_action_packet(target, crystal, death, session))
        reserved = {session.character_id: required}
        observers, delayed = [], []
        for peer in self.online_by_char_name.values():
            if peer is session or peer.preview_visible.get(target) != "npc":
                continue
            sender = peer.senders[0]
            needed = len(public) + (len(redirected) if peer is recipient else 0)
            if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
                delayed.append(peer)
            else:
                observers.append(peer)
                reserved[peer.character_id] = needed
        if updated != session.saved_entry_blob:
            self._checkpoint_trial_save(session, updated)
        applied = crystal.health - health
        if shield and shield.absorbed:
            crystal.commit_shield(shield)
            for value in absorbed:
                self._queue_world_preview(session, struct.pack("<BBHIB", 0x71, 0x91, target, value, 17))
        if crystal.training_dummy:
            self._training_event("impact", impact.skill_id, target, before=crystal.health, after=health,
                                 lucky=impact.lucky, critical=impact.critical.landed)
        crystal.health = health
        # BeHit removes breakable states before applying this contact's posture.
        if health and applied and impact.periodic is None:
            for group in tuple(crystal.effects):
                if breaks_on_hit(combat, group):
                    del crystal.effects[group]
        interrupted = crystal.spend_hit_stamina(combat, shield.primary_damage, impact.at)
        interrupted |= impact.skill_id in (5016, 5017, 7268)
        granted_taunt = None
        if health and impact.soldier_actor and impact.skill_id in combat.soldier_skills:
            status = combat.soldier_skills[impact.skill_id].status
            if isinstance(status, AttributeStack):
                def grant(group, seconds):
                    return session.grant_npc_effect(combat, crystal, group, impact.at, seconds)
                status.apply(combat, crystal.effects, impact.at, grant)
            elif status:
                granted = session.grant_npc_effect(combat, crystal, status.group, impact.at, status.duration)
                if granted and impact.skill_id == 7268:
                    granted_taunt = status.group
        if health and impact.skill_id == 4064:
            effect = combat.wind_effects[4064][0]
            session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
            interrupted = True
        if health and impact.skill_id == 2027 and impact.stage:
            rank = read_player_skills(session.saved_entry_blob)[2027]
            apply_bolt_effect(session, combat, crystal, 2027, rank, now)
        if health and (impact.skill_id == 2026 or (impact.skill_id == 2027 and not impact.stage)):
            taunt = combat.scroll_taunt if impact.skill_id == 2026 else combat.ghost_taunt
            if session.grant_npc_effect(combat, crystal, taunt.group, now, taunt.duration):
                granted_taunt = taunt.group
        if displacement:
            self._displace_target(combat, target, crystal, displacement, now)
            interrupted = True
        if crystal.station_home is not None:
            crystal.return_after = now + 8
        # A training target at its 1-HP floor still receives the method's posture.
        # SetStatus permits the landing transition 5 -> 1 without a new immunity check.
        landing = not impact.launch_height and now < crystal.airborne_until
        if (health and impact.knockdown and impact.periodic is None
                and (landing or not resists_posture(combat, crystal.effects, now))):
            flight = combat.flight_duration(impact.launch_height) if impact.launch_height else 0
            interrupted |= crystal.knock_down(now, impact.knockdown, impact.launch_height, flight)
        if health and impact.periodic is None and (applied or (shift and shift.mode != "push")):
            stun = getattr(combat, "stuns", {}).get(impact.skill_id)
            if stun:
                interrupted |= session.grant_npc_effect(combat, crystal, stun[0], now, stun[1])
        if health and applied and impact.periodic is None:
            if impact.skill_id in RUSH_SKILLS:
                self._grant_sword_buff(session, combat, 12145, now)
            if impact.skill_id in getattr(combat, "units", {}):
                self._apply_unit_effect(session, combat, crystal, impact, now)
            if impact.skill_id == 2044:
                if impact.stage == 1:
                    effect = combat.effects_by_group[484]
                    replace_effect(combat, crystal.effects, effect)
                    session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
                elif impact.stage == 2:
                    self._start_damage_cycle(session, combat, target, crystal, 2033, now, rank=6)
            if impact.skill_id in (2005, 2055):
                rank = read_player_skills(session.saved_entry_blob)[impact.skill_id]
                effect = combat.warrior_effects[impact.skill_id, rank]
                replace_effect(combat, crystal.effects, effect)
                session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
            if impact.skill_id == 3070:
                self._apply_armor_break(session, combat, crystal, now)
            if impact.skill_id == 4016:
                rank = read_player_skills(session.saved_entry_blob)[4016]
                effect = combat.mirror_effects[4016, rank]
                replace_effect(combat, crystal.effects, effect)
                session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
            if impact.skill_id in (4065, 4066, 4067, 4102):
                effects = combat.wind_effects[impact.skill_id]
                for other in effects:
                    crystal.effects.pop(other.group, None)
                effect = effects[int(impact.boosted)]
                session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
                interrupted |= impact.skill_id != 4067
            if impact.skill_id in (4023, 4024, 4025, 4027, 4046):
                rank = read_player_skills(session.saved_entry_blob)[impact.skill_id]
                effect = combat.fire_effects[impact.skill_id, rank]
                replace_effect(combat, crystal.effects, effect)
                session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
                interrupted |= impact.skill_id in (4023, 4025)
            if impact.skill_id == 5045:
                effect = combat.soul_effects[5045, read_player_skills(session.saved_entry_blob)[5045]]
                replace_effect(combat, crystal.effects, effect)
                session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
            if impact.skill_id == 5018 and any(k == 5009 and c.until > now for (k, _), c in crystal.cycles.items()):
                session.grant_npc_effect(combat, crystal, 303, now, 3)
                interrupted = True
            if impact.skill_id == 5049:
                effect = combat.charms[5049, read_player_skills(session.saved_entry_blob)[5049]]
                replace_effect(combat, crystal.effects, effect)
                session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
            if impact.skill_id == 2016:
                session.grant_npc_effect(combat, crystal, combat.shot_slow.group, now, combat.shot_slow.duration)
            if impact.skill_id in (2018, 2021, 3096, 5035, 5056, 4075):
                rank = read_player_skills(session.saved_entry_blob)[impact.skill_id]
                apply_bolt_effect(session, combat, crystal, impact.skill_id, rank, now)
            if impact.skill_id == RING_AREA:
                session.grant_npc_effect(combat, crystal, combat.ring_slow.group, now, combat.ring_slow.duration)
            if impact.skill_id == 3104:
                session.grant_npc_effect(combat, crystal, combat.bone_mark, now, combat.bone_duration)
            if impact.skill_id in (2033, 2043, 3010, 3019, 3090, 4009, 4073, 5009, *RING_BLEED):
                bone = crystal.cycles.get((3010, session.character_id))
                if impact.skill_id == 3019 and bone and now < bone.until:
                    self._start_damage_cycle(session, combat, target, crystal, 3010, now)
                self._start_damage_cycle(session, combat, target, crystal, impact.skill_id, now)
        if crystal.training_dummy and applied:
            # Keep a hit visible if it lands just before a regeneration pulse.
            crystal.recover_at = max(crystal.recover_at or now + 1, now + .45)
        if health and stage and stage.state:
            if stage.state in (9107, 8109):
                self._start_damage_cycle(session, combat, target, crystal, impact.skill_id, now, rank=0)
            else:
                effect = combat.effects_by_group[stage.state]
                replace_effect(combat, crystal.effects, effect)
                session.grant_npc_effect(combat, crystal, effect.group, now, effect.duration)
                interrupted |= stage.state in combat.series_control
        announce_fight = False
        if crystal.sentry is not None and health and (applied or interrupted or stage or impact.skill_id in (
                *STATE_ONLY, *SOUL_STATES, 2022, 2026, 2027, RING_PULL, 4064)):
            fight = self._ensure_sentry_fight(combat, target)
            attacker = session.character_id, session.client_id
            if impact.soldier_actor:
                attacker += (impact.soldier_actor,)
            if applied > 0 and direct and fight.first_attacker is None:
                fight.first_attacker = session.character_id
            announce_fight = not fight.targets
            special = combat.soldier_skills.get(impact.skill_id) if impact.soldier_actor else None
            extra = special.threat if special else getattr(skill, "threat", 0)
            if impact.skill_id == 2004:
                rank = read_player_skills(session.saved_entry_blob)[2004]
                extra = int(combat.manager.table(209).row(2004).cells[16 + 13 * (rank - 1)])
            if stage:
                if stage.extra_threat:
                    rank = read_player_skills(session.saved_entry_blob)[impact.skill_id]
                    extra = combat.extra_threat[impact.skill_id, rank]
            elif impact.skill_id // 1000 == 2 or impact.skill_id in (
                    *STATE_ONLY, *SOUL_STATES, 5009, 5045, 5018, 5019, 5028, 5049, 4061, KING_STRIKE, RING_AREA, RING_ROLL, *RING_BLEED, 5035, 5056, 4073, 4075, 4034, 4096,
                    4021, 4023, 4024, 4025, 4026, 4027, 4029, 4037, 4046, 4062, 3096, 3100, 3105, *WIND_ACTIONS, *MIRROR_ATTACKS):
                rank = read_player_skills(session.saved_entry_blob)[impact.skill_id]
                if impact.periodic is None and impact.stage != 2:
                    extra += combat.extra_threat.get((impact.skill_id, rank), 0)
            buffs = session.soldier.effects if impact.soldier_actor else session.timed_buffs
            multiplier = 10000 + modifier(combat, buffs, 1, 30)
            fight.targets[attacker] = max(0, fight.targets.get(attacker, 0) + (applied + extra) * multiplier // 10000)
            if impact.skill_id in (2026, 7268) or (impact.skill_id == 2027 and not impact.stage):
                if granted_taunt is not None:
                    fight.taunt = attacker
                    fight.taunt_group = granted_taunt
                fight.targets[attacker] = max(fight.targets.values())
                interrupted = True
            if impact.skill_id in (FROST_SKILL, ROOT_SKILL) or interrupted:
                self._interrupt_sentry(combat, crystal, fight, now)
                if not crystal.health:
                    # Vanish already handled the caster death, including any
                    # respawn schedule. Do not apply post-hit states to it.
                    health = 0
                if interrupted or impact.skill_id == ROOT_SKILL:
                    if fight.motion is not None and not displacement:
                        self._npc_move_packet(target, 8, crystal.position, crystal.navigation, .21)
                    fight.motion = None
        if health and impact.skill_id == ROOT_SKILL:
            session.grant_npc_effect(combat, crystal, 12003, now, combat.root_duration)
        if health and impact.soldier_marked:
            unit = impact.soldier_unit or combat.soldier
            session.grant_npc_effect(combat, crystal, unit.break_state, now, unit.break_seconds)
        if health and impact.skill_id in (5005, 5033, 5074, 5076):
            slow = combat.skills[impact.skill_id].slow
            session.grant_npc_effect(combat, crystal, slow.group, now, slow.seconds)
        if (health and session.soldier is not None and session.soldier.fighting and impact.soldier_marked is None
                and session.soldier.target is None):
            session.soldier.target = target, crystal.generation
        if not health:
            if session.trial_repeat is not None and session.trial_repeat[1] == target:
                session.trial_repeat = None
            if crystal.remove_at is None:
                if recipient is None:
                    crystal.rolled_drops = ()
                crystal.die(now, recipient.character_id if has_drop and recipient else None, targets=combat.crystals)
                if crystal.death_due is not None:
                    self._resolve_death_hit(combat, crystal, now)
                if crystal.respawn_seconds:
                    self.world_scene.schedule_respawn(target, crystal, now)
        self._record_combat_hit(session, crystal, target, impact.generation, now, reserved)
        # Each public hit carries absolute HP. Keep only the latest complete
        # group per visible target, including any redirected private drop.
        # A state-only or zero-damage contact carries no replacement HP.
        if public:
            for peer in [session, *observers]:
                peer.pending_npc_hits.pop(target, None)
            for peer in delayed:
                packets = public + redirected if peer is recipient else public
                peer.pending_npc_hits[target] = impact.generation, tuple(packets)
            for packet in public:
                for peer in [session, *observers]:
                    self._queue_world_preview(peer, packet)
        if redirected and any(p is recipient for p in observers):
            for packet in redirected:
                self._queue_world_preview(recipient, packet)
        for packet in own:
            self._queue_world_preview(session, packet)
        if displacement and crystal.push_motion:
            for peer in [session, *observers, *delayed]:
                self._sync_npc_push(peer, target, crystal)
        if any(packet.startswith(b"\x71\xb6\x09\x00") for packet in own):
            self._broadcast_rage(session)
        if announce_fight:
            self._broadcast_npc_action(target, encode_fight_status(target, True))
        return True

    def _record_combat_hit(self, session, crystal, target, generation, now, reserved):
        if self.position_worker is not None and session.rust_position is not None:
            try:
                passive = crystal.training_dummy and crystal.sentry is None
                if passive:
                    # A passive dummy never acquires a threat list. Retain the
                    # combat stance across the gaps between training attacks.
                    session.fight_check_after = now + 5
                else:
                    self.position_worker.fight_hit(session.character_id, session.rust_position,
                                                   target, generation, bool(crystal.health))
                if not session.in_fight and not passive:
                    session.fight_check_after = now + STEP_SECONDS
                self._set_fight_status(session, True, reserved=reserved)
            except PositionWorkerError:
                self.stats["rust_fight_rejections"] += 1

    def _checkpoint_trial_save(self, session, save):
        save = relocate_player_save(save, scene_id=session.scene_id, gzs_index=session.gzs_index,
                                    position_xyz=session.position_xyz)
        self.control_plane.write_v11_save(str(session.character_id), save)
        session.saved_entry_blob = save

    def _open_trial_loot(self, session, target, now, *, arrived=False):
        combat = self.world_scene.trial_combat
        save = session.saved_entry_blob
        if (combat is None or save is None or session.preview_visible.get(target) != "npc"
                or not combat.owns_drop(session.character_id, target, save=save, now=now)):
            return
        crystal = combat.crystals[target]
        if not combat.in_ground_range(save, session.position_xyz, crystal, combat.loot_task_reach):
            self._send_trial_cast_failure(session, 0x8A, release_intent=True)
            return
        approach = session.trial_approach
        if approach and approach.skill_id == LOOT_SKILL and approach.target == target:
            return
        if (session.pending_item_use or session.social_action
                or (session.pending_trial_cast and session.pending_trial_cast.skill_id not in BASIC_SKILLS
                    and session.pending_trial_cast.end_at is None)):
            return
        self._interrupt_trial_cast(session)
        session.loot_target = None
        if not combat.in_ground_range(save, session.position_xyz, crystal, combat.loot_reach):
            if arrived or not self._begin_trial_approach(session, combat, target, now, LOOT_SKILL):
                self._send_trial_cast_failure(session, 0x8A, release_intent=True)
            return
        sender = session.senders[0]
        if nt.seq_distance(sender.next_sequence, sender.base) + 3 > sender.window:
            return
        session.loot_target = target
        self._queue_world_preview(session, encode_scene_ui(7, (target, 0, 0)))
        actor = self.world_scene.player_auto_ids[session.character_id]
        for packet in combat.action_packets(session.position_xyz, actor, target, LOOT_SKILL, 0):
            self._queue_world_preview(session, packet)

    def _collect_trial_loot(self, session):
        combat = self.world_scene.trial_combat
        target = session.loot_target
        if combat is None or target is None or session.preview_visible.get(target) != "npc":
            return
        try:
            result = combat.collect(session.saved_entry_blob, session.character_id, session.position_xyz,
                                    target, int(time.time()), monotonic=time.monotonic())
            if result is None:
                return
            updated, packets = result
            sender = session.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                return
            updated = relocate_player_save(updated, scene_id=session.scene_id, gzs_index=session.gzs_index,
                                           position_xyz=session.position_xyz)
            self.control_plane.write_v11_save(str(session.character_id), updated)
        except (LookupError, ValueError, OSError):
            return
        session.saved_entry_blob = updated
        crystal = combat.crystals[target]
        crystal.clear_drop(time.monotonic(), collected=True)
        session.loot_target = None
        for packet in packets:
            self._queue_world_preview(session, packet)

    def _start_item_use(self, session, position, target, argument):
        runtime = self.world_scene.item_use
        saved = session.saved_entry_blob
        if runtime is None or saved is None:
            return
        use = None
        actor = self.world_scene.player_auto_ids.get(session.character_id)
        if (not target and not argument and session.pending_item_use is None and session.pending_trial_cast is None
                and session.trial_approach is None and session.manual_motion is None
                and session.social_action is None and actor not in session.item_feedback):
            try:
                use = runtime.begin(saved, position, session.scene_id)
            except (LookupError, ValueError):
                pass
        sender = session.senders[0]
        animate = (use is not None and use.acting_skill == 7 and actor is not None
                   and self.position_worker is not None and session.rust_position is not None)
        if nt.seq_distance(sender.next_sequence, sender.base) + 1 + bool(use) + animate > sender.window:
            return
        if use is not None:
            session.pending_item_use = (time.monotonic() + use.steps * LOGIC_STEP_MS / 1000, use)
            self._queue_world_preview(session, struct.pack("<BBBHH", 0x71, 0xCB, 3, use.animation, use.steps))
        self._queue_world_preview(session, struct.pack("<BBBHB", 0x71, 0xCC, 11, position, 255))
        if animate:
            self._start_item_motion(session, actor, use.acting_skill)

    def _item_feedback_pending(self, session):
        return bool(session.item_feedback and
                    self.world_scene.player_auto_ids.get(session.character_id) in session.item_feedback)

    def _start_item_motion(self, session, actor, skill):
        try:
            xyz = session.position_xyz
            navigation = self.world_scene.preview_navigation_id(xyz)
            viewers = self.position_worker.expression_viewers(session.character_id, session.rust_position, skill)
        except (LookupError, ValueError):
            return
        seed = secrets.randbits(32)
        packet = encode_skill_start(actor, skill, 0, 0, seed, session.yaw, xyz[0], xyz[2], navigation)
        notified = set()
        for peer in self._social_viewers(session, actor, viewers):
            sender = peer.senders[0]
            if (actor not in peer.item_feedback
                    and nt.seq_distance(sender.next_sequence, sender.base) < sender.window):
                self._queue_world_preview(peer, packet)
                notified.add(peer.character_id)
        session.action_seed = seed
        session.item_motion = SocialAction(session.pending_item_use[0], seed, session.yaw, frozenset(notified))

    def _finish_item_motion(self, session, use, *, cancelled):
        motion = session.item_motion
        if motion is None:
            return
        session.item_motion = None
        actor = self.world_scene.player_auto_ids[session.character_id]
        stop = encode_skill_stop(actor, motion.seed, motion.yaw)
        own = (struct.pack("<BBBHH", 0x71, 0xCB, 3, use.animation, 2 if cancelled else 1),)
        if cancelled:
            own += (encode_scene_ui(0, (215, 0, 0)),)
        if session.character_id in motion.viewers:
            own += (stop,)
        session.item_feedback[actor] = own
        for peer in self._social_viewers(session, actor, motion.viewers):
            if peer is not session:
                peer.item_feedback[actor] = (stop,)

    def _flush_item_feedback(self, session):
        sender = session.senders[0]
        own = self.world_scene.player_auto_ids.get(session.character_id)
        for actor, packets in tuple(session.item_feedback.items()):
            if actor == own or session.preview_visible.get(actor) == "player":
                if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                    break
                for packet in packets:
                    self._queue_world_preview(session, packet)
            del session.item_feedback[actor]

    def _poll_item_uses(self):
        runtime = self.world_scene.item_use if self.world_scene is not None else None
        if runtime is None:
            return
        now = time.monotonic()
        for session in self.online_by_char_name.values():
            if session.item_feedback:
                self._flush_item_feedback(session)
            pending = session.pending_item_use
            if pending is None or now < pending[0]:
                continue
            session.pending_item_use = None
            try:
                result = runtime.finish(session.saved_entry_blob, pending[1], session.character_id,
                                        session.scene_id, int(time.time()))
                if result is None:
                    self._finish_item_motion(session, pending[1], cancelled=False)
                    continue
                updated, packets = result
                sender = session.senders[0]
                if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                    session.pending_item_use = pending
                    continue
                updated = relocate_player_save(updated, scene_id=session.scene_id, gzs_index=session.gzs_index,
                                               position_xyz=session.position_xyz)
                self.control_plane.write_v11_save(str(session.character_id), updated)
            except (LookupError, ValueError, OSError, PixelScriptError):
                self._finish_item_motion(session, pending[1], cancelled=False)
                continue
            session.saved_entry_blob = updated
            for packet in packets:
                self._queue_world_preview(session, packet)
            self._finish_item_motion(session, pending[1], cancelled=False)

    def _move_equipment(self, session, source, destination):
        tables = self.world_scene.starter_tables
        if tables is None or session.saved_entry_blob is None:
            return
        try:
            result = move_saved_equipment(tables, session.saved_entry_blob, source, destination)
            if result is not None:
                updated, packets = result
                atbs = flat_equipment_attributes(tables, updated)
                if self._publish_equipment_change(session, updated, packets[:1], packets[1:]):
                    session.equipment_flat_atbs = atbs
        except (LookupError, ValueError, OSError):
            return

    def _publish_equipment_change(self, session, updated, before, after=()):
        equipment = player_equipment_appearance(self.world_scene.starter_tables, updated, session.appearance[0])
        auto_id = self.world_scene.player_auto_ids[session.character_id]
        changes = [encode_equipment_appearance(auto_id, slot, new)
                   for slot, (old, new) in enumerate(zip(session.visible_equipment, equipment)) if new != old]
        observers = [peer for peer in self.online_by_char_name.values()
                     if changes and peer is not session and peer.preview_visible.get(auto_id) == "player"]
        for peer in [session, *observers]:
            sender = peer.senders[0]
            needed = len(changes) + (len(before) + len(after) if peer is session else 0)
            if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
                return False
        updated = relocate_player_save(updated, scene_id=session.scene_id, gzs_index=session.gzs_index,
                                       position_xyz=session.position_xyz)
        self.control_plane.write_v11_save(str(session.character_id), updated)
        session.saved_entry_blob = updated
        session.visible_equipment = equipment
        for packet in before:
            self._queue_world_preview(session, packet)
        for packet in changes:
            self._queue_world_preview(session, packet)
            for peer in observers:
                self._queue_world_preview(peer, packet)
        for packet in after:
            self._queue_world_preview(session, packet)
        return True

    def _move_inventory(self, session, source, destination, quantity):
        tables = self.world_scene.starter_tables
        if tables is None or session.saved_entry_blob is None:
            return

        def stack_limit(template):
            row = tables.manager.table(ITEM_TABLE).row(template)
            return parse_int(row.cells[34].strip() or "0")

        try:
            result = move_saved_inventory(session.saved_entry_blob, source, destination, quantity, stack_limit)
            if result is None:
                return
            updated, packets = result
            sender = session.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                return
            updated = relocate_player_save(updated, scene_id=session.scene_id, gzs_index=session.gzs_index,
                                           position_xyz=session.position_xyz)
            self.control_plane.write_v11_save(str(session.character_id), updated)
        except (LookupError, ValueError, OSError):
            return
        session.saved_entry_blob = updated
        for packet in packets:
            self._queue_world_preview(session, packet)

    def _end_novice_dialog(self, session):
        if session.talker_id is not None:
            session.talker_id = None
            self._queue_world_preview(session, encode_scene_ui(3, (0, 0, 0)))

    def _dispatch_chat_channel(self, session: GatewayPeerSession, msg: bytes) -> None:
        if not session.in_world:
            return
        if msg.startswith(b"\x01\x01"):
            try:
                req = nt.decode_private_chat_req(msg)
            except nt.WireError:
                return
            target_session = self.online_by_char_name.get(req["target"])
            if target_session is None or not target_session.handshake_complete or not target_session.in_world:
                return
            delivery = nt.encode_private_chat_delivery(session.character_name, req["text"], vip=0)
            self._queue_encrypted(target_session, 1, delivery)
            session.chat_forwarded += 1


class NativeGatewayClient:
    """Real loopback UDP client driving XCLS2 DH handshake, QuickCrypt Safe channels, NOOP, and GMS/World."""

    def __init__(self, server_addr: tuple[str, int]):
        self.server_addr = server_addr
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.settimeout(0.05)

        self.server_slot = 0
        self.shared_key: bytes | None = None
        self.tx_ciphers: dict[int, nt.NativeQuickCrypt] = {}
        self.rx_ciphers: dict[int, nt.NativeQuickCrypt] = {}
        self.senders: dict[int, nt.SafeSender] = {}
        self.receivers: dict[int, nt.SafeReceiver] = {}
        self.inbox: dict[int, deque[bytes]] = {0: deque(), 1: deque()}
        self.noop_replies: deque[nt.NoopFrame] = deque()
        self.advertised_timers: nt.AdvertisedTimers | None = None
        self.proof_counter = 1
        self.closed = False

    def close_socket(self) -> None:
        self._sock.close()

    def __enter__(self) -> "NativeGatewayClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close_socket()

    def handshake(self, client_id: int, route_password: int, *, timeout: float = 3.0) -> dict[str, Any]:
        c_priv, c_pub = nt.generate_dh_keypair()
        self._sock.sendto(nt.encode_hello(c_pub, client_id, route_password), self.server_addr)

        deadline = time.monotonic() + timeout
        challenge_raw = self._wait_unencrypted_reply(deadline, expected_kind=nt.FRAME_CHALLENGE)
        challenge = nt.decode_challenge(challenge_raw)
        self.server_slot = challenge["server_slot"]
        self.advertised_timers = nt.read_advertised_timers(challenge_raw)
        self.shared_key = nt.derive_shared_key(c_priv, challenge["server_pub128"])

        counter = self.proof_counter
        self.proof_counter += 1
        self._sock.sendto(nt.encode_proof(self.shared_key, counter, peer_slot=self.server_slot), self.server_addr)
        ack_raw = self._wait_unencrypted_reply(deadline, expected_kind=nt.FRAME_PROOF)
        proof_ack = nt.decode_proof_ack(ack_raw)

        self.tx_ciphers = {ch: nt.NativeQuickCrypt(self.shared_key) for ch in (0, 1)}
        self.rx_ciphers = {ch: nt.NativeQuickCrypt(self.shared_key) for ch in (0, 1)}
        self.senders = {ch: nt.SafeSender(self.server_slot, channel=ch) for ch in (0, 1)}
        self.receivers = {ch: nt.SafeReceiver(ch, local_slot=0) for ch in (0, 1)}
        return {"server_slot": self.server_slot, "proof_ack": proof_ack}

    def _wait_unencrypted_reply(self, deadline: float, *, expected_kind: int) -> bytes:
        while time.monotonic() < deadline:
            try:
                raw, _addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            kind, _slot, _ch = nt.open_frame(raw)
            if kind == nt.FRAME_REJECT:
                _, reason = nt.decode_reject(raw)
                raise GatewayProtocolError(f"gateway rejected handshake with reason {reason}", reason_code=reason)
            if kind == nt.FRAME_CLOSE:
                _, reason = nt.decode_close(raw)
                raise GatewayProtocolError(f"gateway closed connection with reason {reason}", reason_code=reason)
            if kind == expected_kind:
                return raw
        raise GatewayProtocolError(f"timed out waiting for frame kind {expected_kind}")

    def send_raw_datagram(self, raw: bytes) -> None:
        """Send an exact raw wire datagram (for testing out-of-order / loss behavior)."""
        self._sock.sendto(raw, self.server_addr)

    def send_noop(self, *, stage: int = 0, timeout: float = 2.0) -> nt.NoopFrame:
        now_ms = (time.monotonic_ns() // 1_000_000) & 0xFFFFFFFF
        self._sock.sendto(nt.encode_noop(self.server_slot, now_ms, 0, stage), self.server_addr)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump_once()
            if self.noop_replies:
                return self.noop_replies.popleft()
        raise GatewayProtocolError("timed out waiting for NOOP reply")

    def pump_once(self) -> int:
        processed = 0
        while True:
            try:
                raw, _addr = self._sock.recvfrom(4096)
            except socket.timeout:
                break
            except BlockingIOError:
                break
            processed += 1
            kind, _slot, ch = nt.open_frame(raw)
            if kind == nt.FRAME_CLOSE:
                _, reason = nt.decode_close(raw)
                self.closed = True
                raise GatewayProtocolError(f"gateway sent CLOSE reason={reason}", reason_code=reason)
            if kind == nt.FRAME_NOOP:
                self.noop_replies.append(nt.decode_noop(raw, local_slot=0))
            elif kind == nt.FRAME_ACK5:
                _, records = nt.decode_ack5(raw)
                for ack_ch, ack in records.items():
                    self.senders[ack_ch].apply_ack(ack)
            elif kind == nt.FRAME_DATA and ch in (0, 1):
                receiver = self.receivers[ch]
                rx_cipher = self.rx_ciphers[ch]
                msgs = receiver.feed(raw, lambda c: rx_cipher.transform(c, decrypt=True))
                if receiver.ack_needed:
                    self._sock.sendto(nt.encode_ack5(self.server_slot, {ch: receiver.build_ack()}), self.server_addr)
                    receiver.ack_needed = False
                self.inbox[ch].extend(msgs)
        return processed

    def send_channel(self, channel: int, payload: bytes, *, wait_ack: bool = True, timeout: float = 3.0,
                     packed: bool = False) -> tuple[bytes, ...]:
        sender = self.senders[channel]
        cipher = self.tx_ciphers[channel]
        frames = sender.queue(payload, lambda p: cipher.transform(p, decrypt=False), packed=packed)
        for raw in frames:
            self._sock.sendto(raw, self.server_addr)
        if wait_ack:
            deadline = time.monotonic() + timeout
            while sender.pending and time.monotonic() < deadline:
                self.pump_once()
            if sender.pending:
                raise GatewayProtocolError(f"channel {channel} ACK5 wait timed out")
        return frames

    def recv_channel(self, channel: int, *, timeout: float = 3.0) -> bytes:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.inbox[channel]:
                return self.inbox[channel].popleft()
            self.pump_once()
        raise GatewayProtocolError(f"timed out waiting for decrypted message on channel {channel}")

    def gms_login(self, account: str, password: str) -> dict[str, Any]:
        req = nt.wrap_client_route(nt.ROUTE_GMS, nt.encode_gms_login_req(account, password))
        self.send_channel(0, req)
        return nt.decode_gms_login_reply(self.recv_channel(0))

    def gms_query_character_info(self) -> dict[str, Any]:
        req = nt.wrap_client_route(nt.ROUTE_GMS, nt.encode_gms_charinfo_req())
        self.send_channel(0, req)
        return nt.decode_gms_charinfo_reply(self.recv_channel(0))

    def gms_query_lobby(self) -> dict[str, Any]:
        requests = [nt.wrap_client_route(nt.ROUTE_GMS, body) for body in (nt.encode_gms_charinfo_req(), b"\x07")]
        self.send_channel(0, nt.pack_messages(requests), packed=True)
        return {"character_info": nt.decode_gms_charinfo_reply(self.recv_channel(0)),
                "character_record_hex": self.recv_channel(0).hex(), "line_list_hex": self.recv_channel(0).hex()}

    def gms_select_character(self, character_id: int) -> dict[str, Any]:
        req = nt.wrap_client_route(nt.ROUTE_GMS, nt.encode_gms_select_char_req(character_id))
        self.send_channel(0, req)
        return nt.decode_gms_select_char_reply(self.recv_channel(0))

    def gms_enter_world(self) -> dict[str, Any]:
        self.send_channel(0, nt.wrap_client_route(nt.ROUTE_GMS, nt.encode_gms_start_game_req()))
        verify = nt.decode_gms_start_verify(self.recv_channel(0))
        confirm = nt.wrap_client_route(nt.ROUTE_GMS, nt.encode_gms_confirm_start_req(verify["transaction_id"]))
        self.send_channel(0, confirm)
        result = nt.decode_gms_start_result(self.recv_channel(0))
        return {"transaction_id": verify["transaction_id"], **result}

    def world_move(self, x: float, y: float, z: float, area_id: int) -> None:
        self.send_channel(0, nt.wrap_client_route(nt.ROUTE_CURRENT_GZS, nt.encode_world_move(x, y, z, area_id)))

    def world_stop(self) -> None:
        self.send_channel(0, nt.wrap_client_route(nt.ROUTE_CURRENT_GZS, nt.encode_world_stop()))

    def world_return_to_selection(self, ping: int = 12) -> dict[str, Any]:
        self.send_channel(0, nt.wrap_client_route(nt.ROUTE_CURRENT_GZS, nt.encode_world_return_to_selection(ping)))
        return nt.decode_gms_endgame_reply(self.recv_channel(0))

    def send_private_chat(self, target: str, text: str) -> None:
        self.send_channel(1, nt.encode_private_chat_req(target, text))

    def recv_private_chat(self, *, timeout: float = 3.0) -> dict[str, Any]:
        return nt.decode_private_chat_delivery(self.recv_channel(1, timeout=timeout))

    def close(self, reason: int = 0) -> None:
        if not self.closed:
            self._sock.sendto(nt.encode_close(self.server_slot, reason), self.server_addr)
            self.closed = True
