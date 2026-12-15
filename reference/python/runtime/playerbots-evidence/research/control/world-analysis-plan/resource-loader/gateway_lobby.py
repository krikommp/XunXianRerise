"""Build the configured loopback lobby replies from isolated test characters."""

import struct

from player_save_codec import encode_player_save, player_save_for_client


# Fixed line-list bytes from the client-visible 70 07 witness. Both entries
# are retained because the terminator and field layout are still under study.
CAPTURED_LINE_LIST = bytes.fromhex("70070100000004ccb0c0c7ff010000010900000004bdbbd2d7ffff00000000")
FIXTURE_MODEL = 4
FIXTURE_LEVEL = 1
FIXTURE_CAREER = 3


def fixture_player_data(session, *, position_xyz=None):
    model, level, career = session.appearance
    return encode_player_save(only_id=session.character_id, account_id=session.account_id,
                              character_name=session.character_name, scene_id=session.scene_id,
                              gzs_index=session.gzs_index,
                              position_xyz=session.position_xyz if position_xyz is None else position_xyz,
                              safe_atbs={0: model, 1: level, 42: career,
                                         58: 1, 59: session.gzs_index})


def character_preview(session, blob=None):
    if blob is None:
        blob = fixture_player_data(session)
    if session.original_client:
        blob = player_save_for_client(blob, full_attributes=True)
    return b"\x70\x04\x00\x00" + struct.pack("<Q", session.character_id) + blob
