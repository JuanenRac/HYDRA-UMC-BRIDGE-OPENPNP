"""An abort and the global stop take the SMEMA outputs down, whatever the key, the board or the store say."""

from __future__ import annotations

import json
import sqlite3
import unittest

from hydra_umc_bridge_openpnp import OpenPnpMqttBridge, SimulatedSmemaNeighbour, SmemaReceiver
from hydra_umc_bridge_openpnp.mqtt_transport import TOPIC_PREFIX, MessageDispatcher
from hydra_umc_sdk.bridge_contract import CellState, MachineState
from hydra_umc_sdk.global_stop import DEFAULT_TOPIC, GlobalStopSettings
from hydra_umc_sdk.job_intake import IdempotencyStore

SAFE_STOP = json.dumps({"state": "SAFE_STOP"}).encode()
READY = json.dumps({"state": "READY"}).encode()


class _Message:
    def __init__(self, topic: str, payload: bytes) -> None:
        self.topic, self.payload, self.retain = topic, payload, True


class _Locked:
    def claim(self, key):
        raise sqlite3.OperationalError("database is locked")


def job(phase: str, key: str, board: str | None = "b1") -> bytes:
    body = {"job_id": "j1", "idempotency_key": key, "source": "orchestrator", "phase": phase, "machine_state": MachineState.IDLE.value, "parameters": {} if board is None else {"board_id": board}}
    return json.dumps(body).encode()


class OutputsFallTests(unittest.TestCase):
    def bridge(self, **keywords) -> OpenPnpMqttBridge:
        upstream = SimulatedSmemaNeighbour()
        self.link = SmemaReceiver(upstream.board_available_line(), upstream.output(), sleep=lambda _seconds: None)
        bridge = OpenPnpMqttBridge(lambda: CellState.READY, smema_receiver=self.link, **keywords)
        return bridge

    def assert_ready(self) -> None:
        self.assertTrue(self.link.set_ready(True, CellState.READY, MachineState.IDLE, fixture_empty=True).asserted)

    def test_an_abort_with_a_used_key_without_a_board_or_with_a_locked_store_lowers_the_outputs(self) -> None:
        for case in ("used key", "no board", "locked store"):
            with self.subTest(case=case):
                bridge = self.bridge()
                bridge._idempotency = IdempotencyStore()
                bridge.handle_message(f"{TOPIC_PREFIX}cmd/job", job("PROCESS", "k1"))
                if case == "locked store":
                    bridge._idempotency = _Locked()  # type: ignore[assignment]
                self.assert_ready()
                payload = job("ABORT", "k1" if case == "used key" else "k2", None if case == "no board" else "b1")
                out = bridge.handle_message(f"{TOPIC_PREFIX}cmd/job", payload)
                self.assertFalse(self.link.asserted)
                self.assertTrue(json.loads(out[0].payload)["allowed"])

    def test_the_watch_lowers_the_outputs_during_a_global_stop(self) -> None:
        bridge = self.bridge(global_stop=GlobalStopSettings(True))
        bridge.global_stop.observe(READY)
        self.assert_ready()
        bridge.global_stop.observe(SAFE_STOP)
        bridge.supervise()
        self.assertFalse(self.link.asserted)

    def test_the_announcement_lowers_the_outputs_without_waiting_for_the_watch(self) -> None:
        bridge = self.bridge(global_stop=GlobalStopSettings(True))
        bridge.global_stop.observe(READY)
        dispatcher = MessageDispatcher(bridge)
        self.addCleanup(dispatcher.close)
        self.assert_ready()
        dispatcher.on_message(None, None, _Message(DEFAULT_TOPIC, SAFE_STOP))
        self.assertFalse(self.link.asserted)


if __name__ == "__main__":
    unittest.main()
