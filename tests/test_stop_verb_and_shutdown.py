# =============================================================================
# HYDRA-UMC-BRIDGE-OPENPNP - the stop of the server, the end of the service and the result QoS
# Copyright (C) 2026 JuanenRac (Electro Hobby 3D) <electrohobby3d@gmail.com>
# GPL-3.0-or-later - see LICENSE
# =============================================================================
"""Regression tests: `cmd/stop` takes the SMEMA outputs down, SIGTERM leaves through the withdrawal and answers travel at QoS 1."""

from __future__ import annotations

import json
import signal
import unittest
from unittest import mock

from hydra_umc_sdk.bridge_contract import CellState

from hydra_umc_bridge_openpnp import OpenPnpMqttBridge, mqtt_transport
from hydra_umc_bridge_openpnp.mqtt_transport import TOPIC_PREFIX


def bridge():
    return OpenPnpMqttBridge(lambda: CellState.READY)


class CommonVerbTests(unittest.TestCase):
    def test_the_three_names_of_the_server_are_answered(self):
        for verb in ("stop", "pause", "resume"):
            publish = bridge().handle_message(f"{TOPIC_PREFIX}cmd/{verb}", b"{}")[0]
            self.assertEqual(publish.topic, f"{TOPIC_PREFIX}cmd/{verb}/result")
            self.assertEqual(publish.qos, 1)
            self.assertFalse(json.loads(publish.payload)["executed"])

    def test_stop_withdraws_both_smema_outputs(self):
        receiver, sender = mock.Mock(), mock.Mock()
        target = OpenPnpMqttBridge(lambda: CellState.READY, smema_receiver=receiver, smema_sender=sender)
        answer = json.loads(target.handle_message(f"{TOPIC_PREFIX}cmd/stop", b"")[0].payload)
        receiver.withdraw.assert_called_once_with()
        sender.withdraw.assert_called_once_with()
        self.assertTrue(answer["executed"])


class ShutdownTests(unittest.TestCase):
    def test_sigterm_leaves_through_the_withdrawal_and_says_offline(self):
        previous = signal.getsignal(signal.SIGTERM)
        client = mock.Mock()
        client.loop_forever.side_effect = lambda: signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        target = bridge()
        try:
            with mock.patch.object(mqtt_transport, "open_bridge_client", return_value=client), mock.patch.object(target, "withdraw_smema") as withdraw:
                with self.assertRaises(SystemExit):
                    mqtt_transport.run_forever(target, "127.0.0.1")
        finally:
            signal.signal(signal.SIGTERM, previous)
        withdraw.assert_called_once_with()
        client.publish.assert_any_call(f"{TOPIC_PREFIX}availability", "offline", qos=1, retain=True)


if __name__ == "__main__":
    unittest.main()
