"""Check rehearsal port selection without binding sockets or reading host settings."""

from unittest import TestCase
from unittest.mock import Mock, call, patch

import rehearsal


class RehearsalPortsTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(rehearsal.sys, "platform", "linux"))
        self.proc = self.enterContext(patch.object(rehearsal, "_LINUX_EPHEMERAL_RANGE"))
        self.draw = self.enterContext(patch.object(rehearsal.secrets, "randbelow"))
        self.probe = Mock()

    def test_all_three_ports_avoid_both_inclusive_boundaries(self):
        self.proc.read_text.return_value = "20003\t43998\n"
        for index, port in enumerate((20000, 43999)):
            with self.subTest(port=port):
                self.probe.reset_mock()
                self.draw.return_value = index
                self.assertEqual(rehearsal.local_port(self.probe), port)
                self.draw.assert_called_with(2)
                self.assertEqual(self.probe.call_args_list, [call("127.0.0.1", port + offset) for offset in range(3)])

    def test_occupied_third_listener_rejects_entire_triple(self):
        self.proc.read_text.return_value = "20003 43998"
        self.draw.side_effect = [0, 1]
        self.probe.side_effect = [None, None, OSError("occupied"), None, None, None]
        self.assertEqual(rehearsal.local_port(self.probe), 43999)
        self.assertEqual(self.probe.call_args_list, [call("127.0.0.1", port)
                                                    for port in (20000, 20001, 20002, 43999, 44000, 44001)])

    def test_occupied_candidates_exhaust_bounded_probes(self):
        self.proc.read_text.return_value = "20003 43998"
        self.draw.return_value = 0
        self.probe.side_effect = OSError("occupied")
        with self.assertRaisesRegex(RuntimeError, "no free local rehearsal port"):
            rehearsal.local_port(self.probe)
        self.assertEqual(self.draw.call_count, 50)
        self.assertEqual(self.probe.call_count, 50)

    def test_no_safe_triple_fails_before_probing(self):
        self.proc.read_text.return_value = "20002 43999"
        with self.assertRaisesRegex(RuntimeError, "No rehearsal port triple"):
            rehearsal.local_port(self.probe)
        self.draw.assert_not_called()
        self.probe.assert_not_called()

    def test_invalid_or_unreadable_kernel_range_fails_closed(self):
        for raw in ("", "32768", "32768 60999 65535", "60999 32768", "0 60999", "32768 65536", "32_768 60999"):
            with self.subTest(raw=raw):
                self.proc.read_text.return_value = raw
                with self.assertRaisesRegex(RuntimeError, "Invalid Linux ephemeral"):
                    rehearsal.local_port(self.probe)
        self.proc.read_text.side_effect = OSError("unreadable")
        with self.assertRaisesRegex(RuntimeError, "Cannot read the Linux ephemeral"):
            rehearsal.local_port(self.probe)
        self.draw.assert_not_called()
        self.probe.assert_not_called()

    def test_windows_preserves_existing_port_window_without_reading_proc(self):
        with patch.object(rehearsal.sys, "platform", "win32"):
            self.draw.return_value = 23999
            self.assertEqual(rehearsal.local_port(self.probe), 43999)
        self.proc.read_text.assert_not_called()
        self.draw.assert_called_once_with(24000)
        self.assertEqual(self.probe.call_args_list, [call("127.0.0.1", port) for port in (43999, 44000, 44001)])
