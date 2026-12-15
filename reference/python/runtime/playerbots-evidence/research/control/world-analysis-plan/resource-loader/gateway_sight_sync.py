"""Apply sight changes in exit, player, object order. Return whether a retry is required."""
import struct

import native_transport as nt
from gateway_sight import nearby
from trial_combat import Crystal
from gateway_world_entry import (
    encode_character_create_followup,
    encode_character_out_of_sight,
    encode_npc_create,
    encode_npc_title,
    encode_player_create,
    encode_still_create,
    encode_still_out_of_sight,
)


def refresh_sight(world, online, radius, send, posture_packet):
    pending = False
    for observer, players, objects in nearby(world, online, radius):
        pending |= _exits(observer, players, objects, send)
        _players(observer, players, world, send, posture_packet)
        pending |= _objects(observer, objects, world, send)
    return pending


def _exits(observer, players, objects, send):
    visible = observer.preview_visible
    exits = sorted(visible.keys() - players.keys() - objects.keys())
    for object_id in exits:
        sender = observer.senders[0]
        # Immediate SetDead consumes the sight exit. Retain the reason
        # across a full sender window even after the object is gone.
        reason = observer.pending_npc_exits.get(object_id)
        retirement = Crystal.death_packets(object_id, reason) if reason is not None else ()
        needed = (len(retirement) or 1) + int(object_id in observer.visible_summons)
        if nt.seq_distance(sender.next_sequence, sender.base) + needed > sender.window:
            return True
        master = observer.visible_summons.pop(object_id, None)
        if master is not None:
            send(observer, struct.pack(
                "<BBHBHHHII", 0x71, 0x85, master, 21, object_id, 0, 0, 0, 0))
        if observer.loot_target == object_id:
            observer.loot_target = None
        delete = encode_still_out_of_sight if visible.pop(object_id) == "still" else encode_character_out_of_sight
        observer.pending_move_methods.pop(object_id, None)
        observer.pending_sword_states.pop(object_id, None)
        observer.visible_sword_states.pop(object_id, None)
        observer.visible_seals.pop(object_id, None)
        for key in tuple(observer.visible_buffs):
            if key[0] == object_id:
                del observer.visible_buffs[key]
        observer.visible_self_states.pop(object_id, None)
        observer.pending_npc_hits.pop(object_id, None)
        observer.visible_posture.pop(object_id, None)
        observer.missed_push.discard(object_id)
        observer.pending_npc_exits.pop(object_id, None)
        for packet in retirement or (delete(object_id),):
            send(observer, packet)
    return False


def _players(observer, players, world, send, posture_packet):
    visible = observer.preview_visible
    for object_id in sorted(players.keys() - visible.keys()):
        peer = players[object_id]
        model, level, career = peer.appearance
        send(observer, encode_player_create(
            object_auto_id=object_id, model=model, level=level, career=career,
            xyz=peer.position_xyz, nav_id=world.preview_navigation_id(peer.position_xyz),
            only_id=peer.character_id, name=peer.character_name, equipment=peer.visible_equipment,
            move_method=peer.move_method))
        send(observer, encode_character_create_followup(object_id))
        visible[object_id] = "player"
        if peer.posture:
            send(observer, posture_packet(object_id, peer.posture))
        elif peer.guard_since is not None:
            send(observer, struct.pack("<BBHBii", 0x71, 0x8E, object_id, 6, 0, 0))
        if peer.in_fight:
            observer.pending_fight_status[object_id] = True
        elif peer.idle_movement is not None:
            observer.pending_idle_movements[object_id] = peer.idle_movement
        if peer.sword_state is not None:
            observer.pending_sword_states[object_id] = peer.sword_state


def _objects(observer, objects, world, send):
    visible = observer.preview_visible
    for object_id in sorted(objects.keys() - visible.keys()):
        obj = objects[object_id]
        if obj["kind"] == "npc":
            combat = world.trial_combat
            crystal = combat.crystals.get(object_id) if combat is not None else None
            health_ratio = (crystal.health_ratio(crystal.health) if crystal is not None
                            else obj.get("health_ratio", 100))
            if obj.get("summon_dead"):
                health_ratio = 0
            if crystal is not None and crystal.mana != crystal.max_mana:
                obj = dict(obj, npc_initial_mana_ratio=crystal.mana_ratio())
            packets = [encode_npc_create(obj, health_ratio=health_ratio),
                       encode_character_create_followup(object_id)]
            if obj.get("npc_title"):
                packets.append(encode_npc_title(object_id, obj["npc_title"]))
            if obj.get("summon_dead"):
                packets.extend(Crystal.death_packets(object_id))
            owner = world.player_auto_ids.get(obj.get("summon_owner"))
            if owner:
                # SendPacket_Creates: flag 20, slot 0 is the summon-to-master link.
                packets.append(struct.pack("<BBHBHHHII", 0x71, 0x85, object_id, 20, 0, owner, 0, 0, 0))
                # AddSummon also registers the child on the master. Slot zero
                # alone cannot populate the master's command bar.
                kind, fight = combat.summon_profiles[obj["template_id"]]
                if fight and observer.character_id == obj["summon_owner"]:
                    # SummonData stores the fight row. SummonEvent reads it
                    # synchronously when the master's link appears.
                    slots = observer.soldier_auto.get(kind, (0, 0))
                    allowed = combat.soldier_bars[fight][1]
                    packets.append(struct.pack("<BBBiii", 0x71, 0xF1, 0x2D, fight,
                                               *(s if s in allowed else 0 for s in slots)))
                packets.append(struct.pack("<BBHBHHHII", 0x71, 0x85, owner, 20, kind, object_id, 0, 0, 0))
            if crystal is not None and crystal.summon:
                link = crystal.summon
                packets.append(struct.pack("<BBHBHHHII", 0x71, 0x85, object_id, 20, 0, link.master, 0, 0, 0))
                packets.append(struct.pack("<BBHBHHHII", 0x71, 0x85, link.master, 20, link.category, object_id, 0, 0, 0))
                owner = link.master
            if crystal is not None and crystal.generation and crystal.health == crystal.max_health:
                # A fresh, unclaimed respawn has idle status and an empty attacker name.
                packets.insert(0, struct.pack("<BBHBii", 0x71, 0x8E, object_id, 0, 0, 0))
                packets.insert(2, struct.pack("<BBH32x", 0x71, 0x98, object_id))
            if crystal is not None and not crystal.health:
                packets.extend(crystal.death_packets(object_id, crystal.death_reason))
                if crystal.owner == observer.character_id:
                    packets.extend(combat.drop_packets(object_id))
            sender = observer.senders[0]
            if nt.seq_distance(sender.next_sequence, sender.base) + len(packets) > sender.window:
                return True
            for packet in packets:
                send(observer, packet)
            if owner:
                observer.visible_summons[object_id] = owner
        else:
            send(observer, encode_still_create(obj))
        visible[object_id] = obj["kind"]
    return False
