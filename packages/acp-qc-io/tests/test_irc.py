"""IRC endpoint names, trajectories and the endpoint pair."""

from __future__ import annotations

from pathlib import Path

import numpy as np

import acp_qc_io as k

from qc_io_helpers import fixture_bytes, fixture_text, mirror_xyz


def test_irc_direction_for_filename_recognises_orca_names():
    """The assertions of ``tests/test_orca_irc.py``, against a name string."""

    forward = "ts_irc_deadbeef_IRC_F.xyz"
    assert k.irc_direction_for_filename(forward) == "forward"
    assert k.irc_direction_for_filename("ts_irc_deadbeef_IRC_B.xyz") == "backward"
    assert k.irc_direction_for_filename("ts_irc_deadbeef_IRC_F_trj.xyz") == "forward"
    assert k.irc_direction_for_filename("ts_irc_deadbeef_IRC_B_trj.xyz") == "backward"
    assert k.irc_direction_for_filename("ts_irc_deadbeef_IRC_Full_trj.xyz") is None
    assert k.irc_direction_for_filename("irc_forward_path.xyz") == "forward"
    assert k.irc_direction_for_filename("irc_backward_path.xyz") == "backward"
    assert k.irc_direction_for_filename("ts_irc_deadbeef.xyz") is None


def test_trajectory_and_full_trajectory_names():
    assert k.is_irc_trajectory_name("job_IRC_Fwd_Traj.xyz")
    assert k.is_irc_full_trajectory_name("ts_IRC_Full_trj.xyz")
    assert not k.is_irc_full_trajectory_name("ts_IRC_F_trj.xyz")


def test_trajectory_frames_and_energies(fixture_bytes, codes):
    result = k.parse_irc_trajectory(
        fixture_bytes("ts_irc_deadbeef_IRC_F_trj.xyz"),
        filename="ts_irc_deadbeef_IRC_F_trj.xyz",
    )
    assert result.parse_state == "complete" and codes(result) == set()
    trajectory = result.value
    # the legacy trajectory heuristic does not know ORCA's _IRC_F/_IRC_B tokens
    assert trajectory.direction == "unknown"
    assert k.irc_direction_for_filename("ts_irc_deadbeef_IRC_F_trj.xyz") == "forward"
    assert [frame.energy_hartree for frame in trajectory.frames] == [
        -76.32325481, -76.33000000, -76.33800000, -76.34100000,
    ]
    assert np.array_equal(trajectory.frames[-1].coords, np.array([[0.0, 0.0, 0.0], [0.8, 0.95, 0.98], [0.0, -0.87, 0.72]]))


def test_direction_label_follows_the_legacy_trajectory_heuristic(fixture_bytes):
    """Legacy ``parse_irc_trajectory_file`` only knows forward/fwd/backward/bwd.

    ORCA's own ``_IRC_F_trj`` / ``_IRC_B_trj`` names are *not* recognised by
    that heuristic (they are by :func:`irc_direction_for_filename`); the
    kernel reproduces the legacy label and documents the difference.
    """

    assert k.parse_irc_trajectory(fixture_bytes("ts_irc_deadbeef_IRC_F_trj.xyz")).value.direction == "unknown"
    orca_name = k.parse_irc_trajectory(
        fixture_bytes("ts_irc_deadbeef_IRC_B_trj.xyz"), filename="ts_irc_deadbeef_IRC_B_trj.xyz"
    )
    assert orca_name.value.direction == "unknown"
    legacy_name = k.parse_irc_trajectory(
        fixture_bytes("ts_irc_deadbeef_IRC_B_trj.xyz"), filename="job_IRC_Bwd_Traj.xyz"
    )
    assert legacy_name.value.direction == "backward"
    assert k.irc_direction_for_filename("ts_irc_deadbeef_IRC_B_trj.xyz") == "backward"


def test_frame_without_energy_is_reported(codes):
    text = "2\nno energy here\nH 0 0 0\nH 1 0 0\n"
    result = k.parse_irc_trajectory(text)
    assert result.parse_state == "partial" and result.value.frames[0].energy_hartree is None
    assert "FRAME_ENERGY_MISSING" in codes(result)


def test_non_finite_frame_energy_is_reported(codes):
    text = "2\nEnergy nan\nH 0 0 0\nH 1 0 0\n"
    result = k.parse_irc_trajectory(text)
    assert result.parse_state == "partial" and result.value.frames[0].energy_hartree is None
    assert "NON_FINITE_VALUE" in codes(result)


def test_cut_off_trajectory(fixture_bytes, codes):
    result = k.parse_irc_trajectory(fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"))
    assert result.parse_state == "partial" and len(result.value.frames) == 2
    assert "TRUNCATED_XYZ_FRAME" in codes(result)


def test_empty_trajectory(codes):
    result = k.parse_irc_trajectory(b"")
    assert result.parse_state == "failed" and result.value is None


# -- endpoint pair ------------------------------------------------------------


def test_endpoint_pair(fixture_bytes, codes):
    result = k.irc_endpoints(
        fixture_bytes("ts_irc_deadbeef_IRC_F.xyz"), fixture_bytes("ts_irc_deadbeef_IRC_B.xyz")
    )
    assert result.parse_state == "complete" and codes(result) == set()
    assert result.value.forward.direction == "forward"
    assert result.value.backward.direction == "backward"
    assert np.array_equal(result.value.forward.frame.coords[1], np.array([0.8, 0.95, 0.98]))
    assert len(result.source_sha256) == 64


def test_pair_digest_is_a_function_of_both_inputs(fixture_bytes):
    forward = fixture_bytes("ts_irc_deadbeef_IRC_F.xyz")
    backward = fixture_bytes("ts_irc_deadbeef_IRC_B.xyz")
    first = k.irc_endpoints(forward, backward).source_sha256
    assert first == k.irc_endpoints(forward, backward).source_sha256
    assert first != k.irc_endpoints(forward, forward).source_sha256
    assert first != k.source_sha256(forward)


def test_missing_endpoint(fixture_bytes, codes):
    """A missing endpoint is never an endpoint pair made of one file."""

    for missing in (b"", "   \n", "not an xyz file\n"):
        result = k.irc_endpoints(fixture_bytes("ts_irc_deadbeef_IRC_F.xyz"), missing)
        assert result.parse_state == "failed" and result.value is None, missing
        assert "MISSING_IRC_ENDPOINT" in codes(result)
        reverse = k.irc_endpoints(missing, fixture_bytes("ts_irc_deadbeef_IRC_B.xyz"))
        assert reverse.parse_state == "failed" and "MISSING_IRC_ENDPOINT" in codes(reverse)


def test_cut_off_endpoint(fixture_bytes, codes):
    result = k.irc_endpoints(
        fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"), fixture_bytes("ts_irc_deadbeef_IRC_B.xyz")
    )
    assert result.parse_state == "partial" and result.value is not None
    assert "TRUNCATED_XYZ_FRAME" in codes(result)
    assert not result.is_complete


def test_identical_endpoints_do_not_form_a_two_ended_path(fixture_bytes, codes):
    forward = fixture_bytes("ts_irc_deadbeef_IRC_F.xyz")
    result = k.irc_endpoints(forward, forward)
    assert result.parse_state == "failed" and result.value is None
    assert "IDENTICAL_IRC_ENDPOINTS" in codes(result)


def test_mirrored_endpoint_is_not_the_same_endpoint(fixture_bytes, fixture_text, codes):
    """Same energy and internal distances, mirrored coordinates: a different geometry."""

    text = fixture_text("ts_irc_deadbeef_IRC_F.xyz")
    result = k.irc_endpoints(fixture_bytes("ts_irc_deadbeef_IRC_F.xyz"), mirror_xyz(text))
    assert result.parse_state == "complete" and "IDENTICAL_IRC_ENDPOINTS" not in codes(result)
    assert np.array_equal(result.value.backward.frame.coords.view(np.uint64), (-result.value.forward.frame.coords).view(np.uint64))


def test_endpoint_atom_counts(fixture_bytes, codes):
    result = k.irc_endpoints(fixture_bytes("ts_irc_deadbeef_IRC_F.xyz"), fixture_text("ts_water.xyz"), expected_atoms=4)
    assert result.parse_state == "failed" and codes(result) == {"ATOM_COUNT_MISMATCH"}
    assert k.irc_endpoints(
        fixture_bytes("ts_irc_deadbeef_IRC_F.xyz"), fixture_bytes("ts_irc_deadbeef_IRC_B.xyz"), expected_atoms=3
    ).parse_state == "complete"


def test_full_trajectory_is_never_used_as_an_endpoint(fixture_bytes):
    """The stitched file is not classified; the legacy discovery never selects it."""

    assert k.irc_direction_for_filename("ts_irc_deadbeef_IRC_Full_trj.xyz") is None
    assert k.is_irc_full_trajectory_name(Path("ts_irc_deadbeef_IRC_Full_trj.xyz").name)
