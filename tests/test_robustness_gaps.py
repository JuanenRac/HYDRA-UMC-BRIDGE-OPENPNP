# =============================================================================
# HYDRA-UMC-BRIDGE-OPENPNP - tests/test_robustness_gaps.py
# Copyright (C) 2026 JuanenRac (Electro Hobby 3D) <electrohobby3d@gmail.com>
# GPL-3.0-or-later - see LICENSE
# =============================================================================
"""Gaps of the edges: a clock that goes back, numbers that are not numbers, names that are not text, files that fail, and a watch whose doubles fail."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from hydra_umc_sdk.bridge_contract import CellState

from hydra_umc_bridge_openpnp import mqtt_transport, remote_settings, service, settings_state
from hydra_umc_bridge_openpnp.settings_state import MAX_STATE_BYTES, SettingsState


class TempFolderCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)


class CellStateClockTests(TempFolderCase):
    def reader(self, now: list[float], max_age: float = 10):
        path = self.folder / "cell"
        config = service.parse_config({"cell_state": {"source": "file", "path": str(path), "max_age_seconds": max_age}})
        return path, service.cell_state_reader(config, clock=lambda: now[0])

    def test_a_clock_that_goes_back_further_than_the_limit_is_safe_stop(self) -> None:
        now = [1000.0]
        path, read = self.reader(now)
        path.write_text(CellState.INHIBITED.value, encoding="utf-8")
        os.utime(path, (1000, 1000))
        now[0] = 995.0  # a little back: still the same reading
        self.assertIs(read(), CellState.INHIBITED)
        now[0] = 900.0  # far back: the file would be "from the future"
        self.assertIs(read(), CellState.SAFE_STOP)

    def test_an_empty_or_binary_cell_file_is_safe_stop(self) -> None:
        now = [1000.0]
        path, read = self.reader(now)
        for content in (b"", b"   \n", b"\xff\xfe\x00\x01"):
            with self.subTest(content=content):
                path.write_bytes(content)
                os.utime(path, (1000, 1000))
                self.assertIs(read(), CellState.SAFE_STOP)


class SmemaWatchSecondsTests(unittest.TestCase):
    def test_what_is_not_a_usable_interval_keeps_the_default(self) -> None:
        name = mqtt_transport.SMEMA_WATCH_ENVIRONMENT_NAME
        default = mqtt_transport.DEFAULT_SMEMA_WATCH_SECONDS
        for raw in ("nan", "NaN", "inf", "-inf", "-1", "-0.5", "abc", "", "   ", "1,5", "0x10"):
            with self.subTest(raw=raw):
                self.assertEqual(mqtt_transport.smema_watch_seconds({name: raw}), default)

    def test_zero_turns_the_watch_off_and_a_number_is_taken(self) -> None:
        name = mqtt_transport.SMEMA_WATCH_ENVIRONMENT_NAME
        self.assertEqual(mqtt_transport.smema_watch_seconds({name: "0"}), 0.0)
        self.assertEqual(mqtt_transport.smema_watch_seconds({name: " 2.5 "}), 2.5)
        self.assertEqual(mqtt_transport.smema_watch_seconds({}), mqtt_transport.DEFAULT_SMEMA_WATCH_SECONDS)


class _Item:
    topic = "hydra/bridges/openpnp/state"
    payload = b"{}"
    retain = False


class WatchSmemaTests(unittest.TestCase):
    def run_watch(self, bridge: mock.Mock, client: mock.Mock) -> None:
        """One round: ``bridge._result`` is what ``supervise`` gives (or raises), and the round ends the watch."""
        stop = threading.Event()
        outcome = bridge._result

        def one_round(*args, **kwargs):
            stop.set()
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        bridge.supervise.side_effect = one_round
        mqtt_transport._watch_smema(bridge, client, 0.0, stop)

    def test_a_round_that_fails_takes_the_outputs_down(self) -> None:
        bridge, client = mock.Mock(), mock.Mock()
        bridge._result = RuntimeError("the line cannot be read")
        with self.assertLogs(mqtt_transport._LOG, "ERROR"):
            self.run_watch(bridge, client)
        bridge.withdraw_smema.assert_called_once_with()
        client.publish.assert_not_called()

    def test_a_withdraw_that_also_fails_is_said_and_the_watch_ends_cleanly(self) -> None:
        bridge, client = mock.Mock(), mock.Mock()
        bridge._result = OSError("no line")
        bridge.withdraw_smema.side_effect = OSError("cannot write")
        with self.assertLogs(mqtt_transport._LOG, "ERROR") as logs:
            self.run_watch(bridge, client)
        self.assertEqual(len(logs.records), 2)

    def test_a_lost_link_does_not_stop_the_publication_of_the_rest(self) -> None:
        bridge, client = mock.Mock(), mock.Mock()
        bridge._result = [_Item(), _Item()]
        client.publish.side_effect = [ConnectionError("link lost"), None]
        with self.assertLogs(mqtt_transport._LOG, "WARNING"):
            self.run_watch(bridge, client)
        self.assertEqual(client.publish.call_count, 2)
        bridge.withdraw_smema.assert_not_called()


class SettingsStateFileTests(TempFolderCase):
    def load(self, data: bytes):
        path = self.folder / "state.json"
        path.write_bytes(data)
        with self.assertLogs(settings_state._LOG, "WARNING") as logs:
            result = SettingsState(path).load()
        self.assertTrue(logs.records)
        return result

    def test_a_file_that_cannot_be_trusted_restores_nothing(self) -> None:
        cases = [
            b"",
            b"not json",
            b"[]",
            b"null",
            b'{"seq": true, "settings": {}}',
            b'{"seq": -1, "settings": {}}',
            b'{"seq": 1.5, "settings": {}}',
            b'{"seq": "3", "settings": {}}',
            b'{"seq": 3, "settings": []}',
            b'{"seq": 3}',
            b'{"seq": 3, "settings": {}}' + b" " * (MAX_STATE_BYTES + 1),
            b"[" * 5000,
            b"\xff\xfe",
        ]
        for data in cases:
            with self.subTest(data=data[:30]):
                self.assertEqual(self.load(data), (-1, {}))

    def test_only_text_and_flags_of_the_values_are_taken_back(self) -> None:
        path = self.folder / "state.json"
        path.write_text(json.dumps({"seq": 7, "settings": {"a": True, "b": "required", "c": 5, "d": None, "e": [1], "f": 1.5}}), encoding="utf-8")
        self.assertEqual(SettingsState(path).load(), (7, {"a": True, "b": "required"}))

    def test_a_missing_file_is_silent(self) -> None:
        self.assertEqual(SettingsState(self.folder / "none.json").load(), (-1, {}))

    def test_a_path_that_is_a_folder_cannot_be_read_and_says_so(self) -> None:
        with self.assertLogs(settings_state._LOG, "WARNING"):
            self.assertEqual(SettingsState(self.folder).load(), (-1, {}))

    def test_a_save_that_cannot_be_made_returns_false_and_leaves_no_temporary(self) -> None:
        blocker = self.folder / "blocker"
        blocker.write_text("a file where a folder should be", encoding="utf-8")
        with self.assertLogs(settings_state._LOG, "WARNING"):
            self.assertFalse(SettingsState(blocker / "state.json").save(1, {"a": True}))
        path = self.folder / "state.json"
        with mock.patch.object(settings_state.os, "replace", side_effect=OSError("denied")), self.assertLogs(settings_state._LOG, "WARNING"):
            self.assertFalse(SettingsState(path).save(1, {"a": True}))
        self.assertEqual(sorted(item.name for item in self.folder.iterdir()), ["blocker"])

    def test_a_failing_cleanup_after_a_failed_save_is_still_a_false(self) -> None:
        path = self.folder / "state.json"
        with (
            mock.patch.object(settings_state.os, "replace", side_effect=OSError("denied")),
            mock.patch.object(settings_state.os, "unlink", side_effect=OSError("busy")),
            self.assertLogs(settings_state._LOG, "WARNING"),
        ):
            self.assertFalse(SettingsState(path).save(1, {}))

    def test_the_state_file_of_the_environment_wins_and_a_blank_one_falls_back_to_the_key(self) -> None:
        environ = {settings_state.STATE_ENVIRONMENT: "  "}
        self.assertEqual(SettingsState.from_environment("key.bin", environ).path, Path("key.bin.state.json"))
        self.assertIsNone(SettingsState.from_environment("", environ))
        named = {settings_state.STATE_ENVIRONMENT: " other.json "}
        self.assertEqual(SettingsState.from_environment("key.bin", named).path, Path("other.json"))


class RemoteSettingsEdgeTests(TempFolderCase):
    def test_a_verifier_without_a_key_remembers_nothing_and_refuses(self) -> None:
        verifier = remote_settings.SettingsVerifier(None)
        verifier.remember({"boardCode": "required"})
        self.assertFalse(verifier.usable)
        self.assertFalse(verifier.accept({"seq": 1}))
        self.assertEqual(verifier.last_reason, "no key")

    def test_remember_ignores_what_is_not_text_or_a_flag(self) -> None:
        state = SettingsState(self.folder / "state.json")
        verifier = remote_settings.SettingsVerifier(b"k" * 32, state=state)
        verifier.remember({"a": 1, "b": None, "c": [True], "d": 2.5})
        self.assertEqual(verifier.remembered, {})
        self.assertFalse((self.folder / "state.json").exists())
        verifier._last_seq = 3  # what a message accepted just before would have left
        verifier.remember({"boardCode": "required", "x": 3})
        self.assertEqual(verifier.remembered, {"boardCode": "required"})
        self.assertEqual(state.load()[1], {"boardCode": "required"})

    def test_stricter_board_code_ignores_what_is_not_a_known_word(self) -> None:
        for remembered in (None, 5, True, [], {}, "", "REQUIRED", "strict"):
            with self.subTest(remembered=remembered):
                self.assertEqual(remote_settings.stricter_board_code("advisory", remembered), "advisory")
        self.assertEqual(remote_settings.stricter_board_code("off", "required"), "required")
        self.assertEqual(remote_settings.stricter_board_code("required", "off"), "required")

    def test_a_message_without_a_verifier_or_too_large_is_dropped(self) -> None:
        self.assertIsNone(remote_settings.parse_remote_settings(b"{}", None))
        verifier = remote_settings.SettingsVerifier(None)
        too_large = b" " * (remote_settings.MAX_SETTINGS_BYTES + 1)
        self.assertIsNone(remote_settings.parse_remote_settings(too_large, verifier))

    def test_a_message_that_is_not_an_object_or_has_no_settings_table_is_dropped(self) -> None:
        verifier = remote_settings.SettingsVerifier(b"k" * 32)
        for payload in (b"[]", b"null", b"7", b'"text"', b"\xff", b"[" * 5000, b'{"schema": 5}', json.dumps({"schema": remote_settings.SIGNED_SCHEMA, "settings": []}).encode()):
            with self.subTest(payload=payload[:30]):
                self.assertIsNone(remote_settings.parse_remote_settings(payload, verifier))


if __name__ == "__main__":
    unittest.main()
