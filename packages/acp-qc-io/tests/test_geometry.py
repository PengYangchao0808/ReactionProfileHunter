"""Geometry text: ORCA coordinate blocks and XYZ frames (incl. mirrored geometry)."""

from __future__ import annotations

import numpy as np

import acp_qc_io as k

from qc_io_helpers import fixture_bytes, fixture_text, mirror_xyz

WATER = np.array([[0.0, 0.0, 0.117300], [0.0, 0.757200, -0.469200], [0.0, -0.757200, -0.469200]])
WATER_FINAL = np.array([[0.0, 0.0, 0.0], [0.0, 0.885410, 0.701230], [0.0, -0.885410, 0.701230]])


# -- ORCA output coordinate blocks -------------------------------------------


def test_every_coordinate_block_in_file_order(fixture_bytes, codes):
    result = k.coordinate_blocks(fixture_bytes("orca_sp_water.out"))
    assert result.parse_state == "complete" and codes(result) == set()
    assert len(result.value) == 2
    for block in result.value:
        assert block.dtype == np.float64 and block.shape == (3, 3)
        assert np.array_equal(block, WATER)


def test_final_coordinates_take_the_last_block(fixture_bytes):
    result = k.final_coordinates(fixture_bytes("orca_optts_freq_water.out"))
    assert result.parse_state == "complete"
    assert len(k.coordinate_blocks(fixture_bytes("orca_optts_freq_water.out")).value) == 3
    assert np.array_equal(result.value, WATER_FINAL)


def test_first_and_last_block_differ_so_the_choice_must_be_explicit(fixture_bytes):
    blocks = k.coordinate_blocks(fixture_bytes("orca_optts_freq_water.out")).value
    assert not np.array_equal(blocks[0], blocks[-1])


def test_no_coordinate_block(fixture_bytes, codes):
    result = k.final_coordinates(fixture_bytes("orca_abnormal.out"))
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"ABNORMAL_TERMINATION", "MISSING_COORDINATE_SECTION"}


def test_atom_count_mismatch_against_the_input_geometry(fixture_bytes, codes):
    result = k.final_coordinates(fixture_bytes("orca_sp_water.out"), expected_atoms=2)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"ATOM_COUNT_MISMATCH"}
    assert k.final_coordinates(fixture_bytes("orca_sp_water.out"), expected_atoms=3).parse_state == "complete"


def test_truncated_output(fixture_bytes, codes):
    """The input block was read; it is not presented as a final geometry."""

    result = k.final_coordinates(fixture_bytes("orca_truncated_opt.out"))
    assert result.parse_state == "partial" and not result.is_complete
    assert {"TRUNCATED_OUTPUT", "MISSING_TERMINATION_RECORD"} <= codes(result)
    assert np.array_equal(result.value, WATER)  # the only (input) block in the file


def test_four_column_layout_is_not_matched_by_the_legacy_block_rule(codes):
    """Documented legacy limitation: exactly three numbers per coordinate line."""

    three = "CARTESIAN COORDINATES (ANGSTROEM)\n---------------------------\n  O  0.000000  0.000000  0.117300\n"
    assert k.final_coordinates(three).parse_state == "partial"  # no banner
    four = "CARTESIAN COORDINATES (ANGSTROEM)\n---------------------------\n  O  0.000000  0.000000  0.117300  0.000000\n"
    result = k.final_coordinates(four)
    assert result.parse_state == "failed" and result.value is None
    assert {"MISSING_COORDINATE_SECTION", "MISSING_TERMINATION_RECORD"} <= codes(result)


# -- XYZ multi-frame files ----------------------------------------------------


def test_trajectory_frames(fixture_bytes, codes):
    result = k.xyz_frames(fixture_bytes("ts_irc_deadbeef_IRC_F_trj.xyz"))
    assert result.parse_state == "complete" and codes(result) == set()
    frames = result.value
    assert [frame.index for frame in frames] == [0, 1, 2, 3]
    assert [frame.comment for frame in frames[1:]] == ["Energy -76.33000000", "Energy -76.33800000", "Energy -76.34100000"]
    assert np.array_equal(frames[-1].coords, np.array([[0.0, 0.0, 0.0], [0.8, 0.95, 0.98], [0.0, -0.87, 0.72]]))
    assert frames[-1].symbols == ("O", "H", "H") and frames[-1].declared_atoms == 3
    assert frames[-1].start_line == 16 and frames[-1].end_line == 20


def test_last_frame_text_is_verbatim(fixture_text, fixture_bytes):
    expected = (
        "3\nEnergy -76.34100000\nO 0.00000000 0.00000000 0.00000000\n"
        "H 0.80000000 0.95000000 0.98000000\nH 0.00000000 -0.87000000 0.72000000\n"
    )
    assert expected in fixture_text("ts_irc_deadbeef_IRC_F_trj.xyz")
    result = k.last_xyz_frame(fixture_bytes("ts_irc_deadbeef_IRC_F_trj.xyz"))
    assert result.parse_state == "complete" and result.value == expected


def test_single_frame_endpoint(fixture_bytes):
    result = k.last_xyz_frame(fixture_bytes("ts_irc_deadbeef_IRC_B.xyz"))
    assert result.parse_state == "complete"
    assert result.value == fixture_text("ts_irc_deadbeef_IRC_B.xyz")


def test_cut_off_last_frame_is_not_replaced_silently(fixture_bytes, codes):
    result = k.last_xyz_frame(fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"))
    assert result.parse_state == "partial"
    assert "TRUNCATED_XYZ_FRAME" in codes(result)
    assert "Energy -76.33000000" in result.value  # the previous complete frame


def test_malformed_frame_is_reported(codes):
    text = "2\na\nH 0.00000000 0.00000000 0.00000000\nthis row is not an atom\n"
    result = k.xyz_frames(text)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"MALFORMED_XYZ_FRAME"}


def test_non_positive_atom_count_stops_the_walk(fixture_bytes, codes):
    """The legacy walkers loop forever on the ``-2`` line of this file."""

    result = k.xyz_frames(fixture_bytes("bad_count.xyz"))
    assert result.parse_state == "partial"
    assert "INVALID_ATOM_COUNT" in codes(result)
    assert len(result.value) == 1
    for text in ("0\na\nH 0 0 0\n", "-1\na\nH 0 0 0\n", "-3\na\nH 0 0 0\n"):
        walked = k.xyz_frames(text)
        assert walked.parse_state == "failed" and "INVALID_ATOM_COUNT" in {item.code for item in walked.diagnostics}


def test_text_without_frames(codes):
    result = k.xyz_frames("hello\nworld\n")
    assert result.parse_state == "failed" and codes(result) == {"MISSING_XYZ_FRAME"}


def test_frame_count(fixture_bytes, codes):
    assert k.count_xyz_frames(fixture_bytes("ts_irc_deadbeef_IRC_F_trj.xyz")).value == 4
    assert k.count_xyz_frames(fixture_bytes("ts_irc_deadbeef_IRC_Full_trj.xyz")).value == 2
    cut = k.count_xyz_frames(fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"))
    assert cut.parse_state == "partial" and cut.value == 2 and "TRUNCATED_XYZ_FRAME" in codes(cut)
    assert k.count_xyz_frames(b"").value is None  # zero frames is not a successful 0


def test_comment_and_separator_lines_are_skipped():
    text = "---\n\n1\nsingle atom\nH 0.00000000 0.00000000 0.00000000\n---\n"
    result = k.xyz_frames(text)
    assert result.parse_state == "complete" and result.value[0].declared_atoms == 1


# -- one strict XYZ frame -----------------------------------------------------


def test_parse_single_frame(fixture_bytes, codes):
    result = k.parse_xyz_frame(fixture_bytes("ts_water.xyz"))
    assert result.parse_state == "complete" and codes(result) == set()
    assert result.value.symbols == ("O", "H", "H")
    assert np.array_equal(result.value.coords, np.array([[0.0, 0.0, 0.0], [0.0, 0.87, 0.72], [0.0, -0.87, 0.72]]))
    assert result.value.comment == "ts"


def test_mirrored_geometry_is_parsed_as_the_mirror_and_never_canonicalised(fixture_text, fixture_bytes):
    text = fixture_text("ts_irc_deadbeef_IRC_F_trj.xyz")
    original = k.xyz_frames(fixture_bytes("ts_irc_deadbeef_IRC_F_trj.xyz")).value
    mirrored = k.xyz_frames(mirror_xyz(text)).value
    assert len(original) == len(mirrored) == 4
    for before, after in zip(original, mirrored):
        assert before.symbols == after.symbols and before.comment == after.comment
        # bitwise negation of every coordinate, sign of zero included; no
        # re-orientation, centring or canonicalisation
        assert np.array_equal(after.coords.view(np.uint64), (-before.coords).view(np.uint64))
        assert not np.array_equal(after.coords, before.coords)
    single = k.parse_xyz_frame(mirror_xyz(fixture_text("ts_water.xyz")))
    reference = k.parse_xyz_frame(fixture_bytes("ts_water.xyz")).value.coords
    assert np.array_equal(single.value.coords, -reference)
    assert single.parse_state == "complete"


def test_single_frame_negatives(fixture_bytes, codes):
    assert k.parse_xyz_frame(fixture_bytes("ts_water.xyz"), expected_atoms=2).parse_state == "failed"
    assert codes(k.parse_xyz_frame(fixture_bytes("ts_water.xyz"), expected_atoms=2)) == {"ATOM_COUNT_MISMATCH"}
    truncated = k.parse_xyz_frame("3\na\nO 0.00000000 0.00000000 0.00000000\n")
    assert truncated.parse_state == "failed" and "TRUNCATED_XYZ_FRAME" in codes(truncated)
    non_finite = k.parse_xyz_frame("1\na\nH nan 0.00000000 0.00000000\n")
    assert non_finite.parse_state == "failed" and "NON_FINITE_VALUE" in codes(non_finite)
    bad_count = k.parse_xyz_frame("abc\na\nH 0.0 0.0 0.0\n")
    assert bad_count.parse_state == "failed" and "INVALID_ATOM_COUNT" in codes(bad_count)
    assert k.parse_xyz_frame(b"").parse_state == "failed"


def test_multi_frame_file_handed_to_the_single_frame_reader(fixture_bytes, codes):
    result = k.parse_xyz_frame(fixture_bytes("ts_irc_deadbeef_IRC_F_trj.xyz"))
    assert result.parse_state == "complete" and "MULTIPLE_XYZ_FRAMES" in codes(result)
    assert [item.severity for item in result.diagnostics] == ["warning"]
    assert np.array_equal(result.value.coords, np.array([[0.0, 0.0, 0.0], [0.1, 0.89, 0.77], [0.0, -0.87, 0.72]]))
