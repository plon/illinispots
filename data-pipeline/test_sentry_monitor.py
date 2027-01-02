import unittest
from functools import partial
from unittest.mock import patch

import sentry_sdk
from sentry_sdk.transport import Transport

import sentry_monitor


class SentryMonitorTest(unittest.TestCase):
    def test_configured_monitor_accepts_sdk_options_and_sends_checkin(self):
        from sentry_sdk.crons import MonitorStatus, capture_checkin

        envelopes = []

        class LocalTransport(Transport):
            def capture_envelope(self, envelope):
                envelopes.append(envelope)

        previous = sentry_sdk.get_global_scope().client
        self.addCleanup(sentry_sdk.get_global_scope().set_client, previous)
        with (
            patch.dict("os.environ", {"SENTRY_DSN": "https://test@example.invalid/1"}),
            patch.object(
                sentry_sdk, "init",
                partial(sentry_sdk.init, transport=LocalTransport(), default_integrations=False),
            ),
        ):
            self.assertIs(sentry_monitor.initialize_sentry(), sentry_sdk)
            client = sentry_sdk.get_client()
            self.addCleanup(client.close)
            self.assertFalse(client.options["data_collection"]["user_info"])
            check_in_id = capture_checkin(monitor_slug="test", status=MonitorStatus.OK)
            sentry_sdk.flush()
            self.assertTrue(check_in_id)
            self.assertEqual(envelopes[0].items[0].type, "check_in")
