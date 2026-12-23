"""Automated tests for Flow (protocol, multi-client clipboard hub, audio framing, clipboard)."""

from __future__ import annotations

import ctypes
import json
import socket
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from flow import APP_VERSION
from flow.audio_stream import AudioReceiver, apply_pcm_gain, pack_audio_header, unpack_audio_header
from flow.clipboard_hub import ClipboardClient, ClipboardHost
from flow.clipboard_win import ClipboardError, get_sequence_number, read_clipboard, set_files, set_text
from flow.config import FlowConfig, load_config, save_config
from flow.hotkeys import (
    hotkey_matches_event,
    key_name_to_vk,
    mouse_name_to_button,
    parse_key_combo,
    screen_allowed,
    vk_to_key_name,
)
from flow.logger import FlowLogger
from flow.input_injector import INPUT, InputInjector, VirtualDesktop, list_monitors
from flow.input_kvm import (
    EV_ENTER,
    EV_KEY,
    EV_LEAVE,
    EV_MOUSE_ABS,
    EV_MOUSE_BTN,
    EV_MOUSE_REL,
    KBDLLHOOKSTRUCT,
    MSLLHOOKSTRUCT,
    POINT,
    WM_KEYDOWN,
    WM_MOUSEMOVE,
    InputClient,
    InputHost,
    _RemoteScreen,
    find_grid_neighbor,
    pack_input_event,
    pack_input_hello,
    unpack_input_event,
    unpack_input_hello,
)
from flow.protocol import (
    HEADER_STRUCT,
    MAGIC,
    ProtocolError,
    TYPE_FILES,
    TYPE_HELLO,
    TYPE_IMAGE,
    TYPE_TEXT,
    VERSION,
    decode_hello_identity,
    encode_hello_identity,
    receive_message,
    send_files,
    send_hello,
    send_image,
    send_text,
)
from flow.service import FlowServiceManager
from flow.updater import is_newer_version, parse_version


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestProtocol(unittest.TestCase):
    def _tcp_pair(self) -> tuple[socket.socket, socket.socket]:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.connect(("127.0.0.1", port))
        conn, _ = srv.accept()
        srv.close()
        return client, conn

    def test_hello_and_text_roundtrip(self) -> None:
        client, conn = self._tcp_pair()
        sender_id = uuid.uuid4().bytes
        with tempfile.TemporaryDirectory() as tmp:
            send_hello(client, sender_id, "PC-TESTE")
            send_text(client, sender_id, "Olá multi-PC!")

            got_id1, type1, data1 = receive_message(conn, Path(tmp))
            got_id2, type2, data2 = receive_message(conn, Path(tmp))

        client.close()
        conn.close()
        self.assertEqual((got_id1, type1, data1), (sender_id, TYPE_HELLO, "PC-TESTE"))
        self.assertEqual((got_id2, type2, data2), (sender_id, TYPE_TEXT, "Olá multi-PC!"))

    def test_image_roundtrip(self) -> None:
        client, conn = self._tcp_pair()
        sender_id = uuid.uuid4().bytes
        sample_dib = b"\x28\x00\x00\x00" + bytes(range(256)) * 500
        with tempfile.TemporaryDirectory() as tmp:
            t = threading.Thread(target=send_image, args=(client, sender_id, sample_dib))
            t.start()
            got_id, msg_type, data = receive_message(conn, Path(tmp))
            t.join()
        client.close()
        conn.close()
        self.assertEqual((got_id, msg_type, data), (sender_id, TYPE_IMAGE, sample_dib))

    def test_files_and_folders_roundtrip(self) -> None:
        client, conn = self._tcp_pair()
        sender_id = uuid.uuid4().bytes
        with tempfile.TemporaryDirectory() as src_tmp, tempfile.TemporaryDirectory() as dst_tmp:
            src = Path(src_tmp)
            file1 = src / "doc.txt"
            file1.write_text("conteudo", encoding="utf-8")
            folder = src / "pasta"
            (folder / "vazia").mkdir(parents=True)

            t = threading.Thread(
                target=send_files, args=(client, sender_id, [str(file1), str(folder)])
            )
            t.start()
            got_id, msg_type, data = receive_message(conn, Path(dst_tmp))
            t.join()
            client.close()
            conn.close()

            self.assertEqual(got_id, sender_id)
            self.assertEqual(msg_type, TYPE_FILES)
            self.assertEqual(len(data), 2)  # type: ignore[arg-type]
            self.assertEqual((Path(dst_tmp) / "doc.txt").read_text(encoding="utf-8"), "conteudo")
            self.assertTrue((Path(dst_tmp) / "pasta" / "vazia").is_dir())

    def test_rejects_path_traversal(self) -> None:
        client, conn = self._tcp_pair()
        sender_id = uuid.uuid4().bytes
        meta = json.dumps(
            {
                "files": [{"rel_path": "../fora.txt", "size": 3}],
                "empty_dirs": [],
                "top_names": ["../fora.txt"],
            }
        ).encode("utf-8")
        header = HEADER_STRUCT.pack(MAGIC, VERSION, sender_id, TYPE_FILES, len(meta))
        client.sendall(header + meta + b"abc")
        client.close()
        with tempfile.TemporaryDirectory() as dst_tmp:
            with self.assertRaises(ProtocolError):
                receive_message(conn, Path(dst_tmp))
        conn.close()


class TestAudioHeader(unittest.TestCase):
    def test_audio_header_roundtrip(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.connect(("127.0.0.1", port))
        conn, _ = srv.accept()
        srv.close()

        client.sendall(pack_audio_header(48000, 2, 2, "CLIENTE-SALA"))
        rate, ch, width, name = unpack_audio_header(conn)
        client.close()
        conn.close()

        self.assertEqual((rate, ch, width, name), (48000, 2, 2, "CLIENTE-SALA"))

    def test_pcm_volume_and_mute_control(self) -> None:
        import array

        samples = array.array("h", [1000, -1000, 20000, -20000])
        raw = samples.tobytes()

        self.assertEqual(apply_pcm_gain(raw, 1.0, 2), raw)
        self.assertEqual(apply_pcm_gain(raw, 0.0, 2), b"\x00" * len(raw))

        half = array.array("h")
        half.frombytes(apply_pcm_gain(raw, 0.5, 2))
        self.assertEqual(list(half), [500, -500, 10000, -10000])

        recv = AudioReceiver(initial_prefs={"PC-SALA": {"volume": 60, "muted": False}})
        self.assertAlmostEqual(recv.get_client_gain("PC-SALA"), 0.6)
        self.assertAlmostEqual(recv.get_client_gain("pc-sala"), 0.6)

        recv.set_client_audio("PC-SALA", 80, True)
        self.assertEqual(recv.get_client_gain("PC-SALA"), 0.0)

        recv.set_client_audio("PC-SALA", 40, False)
        self.assertAlmostEqual(recv.get_client_gain("PC-SALA"), 0.4)


class TestInputKvm(unittest.TestCase):
    def test_input_hello_and_event_roundtrip(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.connect(("127.0.0.1", port))
        conn, _ = srv.accept()
        srv.close()

        client.sendall(pack_input_hello(1920, 1080, "PC-SEM-MOUSE"))
        w, h, name = unpack_input_hello(conn)
        self.assertEqual((w, h, name), (1920, 1080, "PC-SEM-MOUSE"))

        conn.sendall(pack_input_event(EV_MOUSE_ABS, 500, 300))
        ev = unpack_input_event(client)
        self.assertEqual(ev, (EV_MOUSE_ABS, 500, 300, 0, 0))

        client.close()
        conn.close()

    def test_host_screen_edge_switching_and_keyboard_follow(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        client_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client_sock.connect(("127.0.0.1", port))
        conn, _ = srv.accept()
        srv.close()

        host = InputHost(input_port=0)
        host._host_x = 0
        host._host_y = 0
        host._host_w = 1920
        host._host_h = 1080
        host._center_x = 960
        host._center_y = 540

        screen = _RemoteScreen(conn, "127.0.0.1", "CLIENTE-1", 1280, 720)
        host._screens.append(screen)

        try:
            with mock.patch("flow.input_kvm.user32.SetCursorPos"):
                # Move mouse to right edge of Host -> enters Client 1
                suppress = host._handle_mouse_event(
                    WM_MOUSEMOVE, MSLLHOOKSTRUCT(pt=POINT(1919, 540))
                )
                self.assertTrue(suppress)
                self.assertEqual(host._active_idx, 0)

                ev_enter = unpack_input_event(client_sock)
                self.assertEqual(ev_enter[0], EV_ENTER)

                # Keyboard event while on Client 1 -> forwarded to Client 1
                kb_suppress = host._handle_key_event(
                    WM_KEYDOWN, KBDLLHOOKSTRUCT(vkCode=65, scanCode=30, flags=0)
                )
                self.assertTrue(kb_suppress)
                ev_key = unpack_input_event(client_sock)
                self.assertEqual(ev_key, (EV_KEY, 65, 30, 0, 1))

                # Move mouse past left edge of Client 1 -> returns to Host
                suppress_back = host._handle_mouse_event(
                    WM_MOUSEMOVE, MSLLHOOKSTRUCT(pt=POINT(host._center_x - 20, host._center_y))
                )
                self.assertTrue(suppress_back)
                self.assertEqual(host._active_idx, -1)
                ev_leave = unpack_input_event(client_sock)
                self.assertEqual(ev_leave[0], EV_LEAVE)
        finally:
            screen.close()
            client_sock.close()


class _RecordingBackend:
    name = "Fake"

    def __init__(self) -> None:
        self.events: list[tuple] = []
        self.flushes = 0

    def move_absolute(self, nx: int, ny: int) -> None:
        self.events.append(("abs", nx, ny))

    def move_relative(self, dx: int, dy: int) -> None:
        self.events.append(("rel", dx, dy))

    def button(self, button: int, down: bool) -> None:
        self.events.append(("btn", button, down))

    def wheel(self, delta: int, horizontal: bool) -> None:
        self.events.append(("wheel", delta, horizontal))

    def key(self, vk: int, scan: int, extended: bool, down: bool) -> None:
        self.events.append(("key", vk, down))

    def flush(self) -> int:
        self.flushes += 1
        return 0


class TestInputInjector(unittest.TestCase):
    def test_input_struct_size_is_64bit_layout(self) -> None:
        self.assertEqual(ctypes.sizeof(INPUT), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)

    def test_virtual_desktop_normalization_multi_monitor(self) -> None:
        # Monitor secundário à esquerda: área virtual começa em x=-1920
        vd = VirtualDesktop(x=-1920, y=0, width=3840, height=1080)
        self.assertEqual(vd.normalize(-1920, 0), (0, 0))
        self.assertEqual(vd.normalize(1919, 1079), (65535, 65535))
        self.assertEqual(vd.normalize(99999, -50), (65535, 0))  # clamp
        mid_x, _ = vd.normalize(0, 0)  # canto do monitor principal
        self.assertAlmostEqual(mid_x, 1920 * 65535 / 3839, delta=1)

    def test_coalescing_order_and_release_on_leave(self) -> None:
        backend = _RecordingBackend()
        inj = InputInjector(backend=backend, mousekeys_mode="never")
        # Enfileira antes de iniciar para garantir um único lote determinístico.
        inj.enter(10, 10)
        for i in range(20, 41, 10):
            inj.move_absolute(i, i)
        inj.button(1, True)
        inj.move_relative(3, 0)
        inj.move_relative(2, 1)
        inj.key(65, 30, False, True)
        inj.leave()
        inj.start()
        inj.stop()

        vd = inj.desktop
        norm = lambda x, y: vd.normalize(vd.x + x, vd.y + y)  # noqa: E731
        ev = backend.events

        # enter: posição + wake-up relativo (0,0 / +1 / -1) + reposicionamento
        self.assertEqual(ev[0], ("abs", *norm(10, 10)))
        self.assertEqual(ev[1:4], [("rel", 0, 0), ("rel", 1, 0), ("rel", -1, 0)])
        self.assertEqual(ev[4], ("abs", *norm(10, 10)))
        # 3 movimentos absolutos coalescidos em 1, antes do clique
        self.assertEqual(ev[5], ("abs", *norm(40, 40)))
        self.assertEqual(ev[6], ("btn", 1, True))
        # relativos somados, antes da tecla
        self.assertEqual(ev[7], ("rel", 5, 1))
        self.assertEqual(ev[8], ("key", 65, True))
        # leave: solta tecla e botão presos e estaciona no canto
        self.assertIn(("key", 65, False), ev[9:11])
        self.assertIn(("btn", 1, False), ev[9:11])
        self.assertEqual(ev[11], ("abs", *norm(0, vd.height - 1)))
        self.assertEqual(inj.wake_count, 1)

    def test_client_dispatch_maps_protocol_to_injector(self) -> None:
        backend = _RecordingBackend()
        client = InputClient("127.0.0.1", input_port=0, mousekeys_mode="never")
        client.injector = InputInjector(backend=backend, mousekeys_mode="never")
        client._dispatch(EV_ENTER, 5, 5, 0, 0)
        client._dispatch(EV_MOUSE_REL, 4, -2, 0, 0)
        client._dispatch(EV_KEY, 66, 48, 0, 1)
        client._dispatch(EV_KEY, 66, 48, 0, 0)
        client._dispatch(EV_LEAVE, 0, 0, 0, 0)
        client.injector.start()
        client.injector.stop()
        kinds = [e[0] for e in backend.events]
        self.assertIn(("rel", 4, -2), backend.events)
        self.assertEqual([e for e in backend.events if e[0] == "key"], [("key", 66, True), ("key", 66, False)])
        self.assertEqual(kinds[0], "abs")


class TestMultiClientClipboardHub(unittest.TestCase):
    def test_host_and_three_clients_relay(self) -> None:
        port = _free_port()
        events: dict[str, list[tuple[str, object]]] = {
            "host": [],
            "c1": [],
            "c2": [],
            "c3": [],
        }
        lock = threading.Lock()

        def make_apply(name: str):
            def _apply(self, source_label: str, msg_type: int, data: object) -> None:
                with lock:
                    events[name].append((source_label, (msg_type, data)))
            return _apply

        host = ClipboardHost(tcp_port=port, poll_interval=10.0)
        c1 = ClipboardClient("127.0.0.1", tcp_port=port, poll_interval=10.0)
        c2 = ClipboardClient("127.0.0.1", tcp_port=port, poll_interval=10.0)
        c3 = ClipboardClient("127.0.0.1", tcp_port=port, poll_interval=10.0)

        with (
            mock.patch.object(host, "_apply_received_to_clipboard", make_apply("host").__get__(host)),
            mock.patch.object(c1, "_apply_received_to_clipboard", make_apply("c1").__get__(c1)),
            mock.patch.object(c2, "_apply_received_to_clipboard", make_apply("c2").__get__(c2)),
            mock.patch.object(c3, "_apply_received_to_clipboard", make_apply("c3").__get__(c3)),
        ):
            host.start()
            c1.start()
            c2.start()
            c3.start()
            try:
                deadline = time.time() + 5.0
                while host.client_count() < 3 and time.time() < deadline:
                    time.sleep(0.05)
                self.assertEqual(host.client_count(), 3)

                # 1) Host copies text -> all 3 clients receive it
                host._on_host_local_copy("text", "Do Host para todos")
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    with lock:
                        if len(events["c1"]) >= 1 and len(events["c2"]) >= 1 and len(events["c3"]) >= 1:
                            break
                    time.sleep(0.05)
                self.assertEqual(events["c1"][-1][1], (TYPE_TEXT, "Do Host para todos"))
                self.assertEqual(events["c2"][-1][1], (TYPE_TEXT, "Do Host para todos"))
                self.assertEqual(events["c3"][-1][1], (TYPE_TEXT, "Do Host para todos"))

                # 2) Client 1 copies text -> Host, c2, c3 receive it; c1 does NOT
                c1_count_before = len(events["c1"])
                c1._on_client_local_copy("text", "Do Cliente 1")
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    with lock:
                        if (
                            len(events["host"]) >= 1
                            and len(events["c2"]) >= 2
                            and len(events["c3"]) >= 2
                        ):
                            break
                    time.sleep(0.05)
                self.assertEqual(events["host"][-1][1], (TYPE_TEXT, "Do Cliente 1"))
                self.assertEqual(events["c2"][-1][1], (TYPE_TEXT, "Do Cliente 1"))
                self.assertEqual(events["c3"][-1][1], (TYPE_TEXT, "Do Cliente 1"))
                self.assertEqual(len(events["c1"]), c1_count_before)
            finally:
                c1.stop()
                c2.stop()
                c3.stop()
                host.stop()

    def test_per_client_clipboard_enable_disable(self) -> None:
        host = ClipboardHost(
            tcp_port=0,
            poll_interval=10.0,
            initial_prefs={"PC-BLOQUEADO": {"clipboard_enabled": False}},
        )
        self.assertFalse(host.is_client_enabled("PC-BLOQUEADO"))
        self.assertFalse(host.is_client_enabled("pc-bloqueado"))
        self.assertTrue(host.is_client_enabled("PC-LIBERADO"))

        host.set_client_clipboard("PC-BLOQUEADO", True)
        self.assertTrue(host.is_client_enabled("PC-BLOQUEADO"))

        host.set_client_clipboard("PC-LIBERADO", False)
        self.assertFalse(host.is_client_enabled("PC-LIBERADO"))


class TestWindowsClipboard(unittest.TestCase):
    def test_clipboard_read_does_not_crash(self) -> None:
        seq = get_sequence_number()
        self.assertIsInstance(seq, int)
        res = read_clipboard()
        self.assertTrue(res is None or isinstance(res, tuple))

    def test_clipboard_write_when_permitted(self) -> None:
        previous = read_clipboard()
        try:
            try:
                seq1 = set_text("Flow Teste")
            except ClipboardError as exc:
                self.skipTest(f"Escrita bloqueada pelo ambiente: {exc}")
                return
            self.assertEqual(get_sequence_number(), seq1)
            with tempfile.TemporaryDirectory() as tmp:
                f1 = Path(tmp) / "a.txt"
                f1.write_text("a", encoding="utf-8")
                seq2 = set_files([str(f1)])
                self.assertEqual(get_sequence_number(), seq2)
        finally:
            if previous is not None:
                prev_kind, prev_data = previous
                try:
                    if prev_kind == "text":
                        set_text(str(prev_data))
                    elif prev_kind == "files":
                        set_files(list(prev_data))  # type: ignore[arg-type]
                except ClipboardError:
                    pass


class TestConfigAndLogger(unittest.TestCase):
    def test_config_save_and_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            original = FlowConfig(
                pc_name="PC-ESTUDIO",
                language="English",
                port=51000,
                auto_start=True,
                start_minimized=True,
                log_level="DEBUG",
                role="client",
                host_ip="192.168.1.99",
                enable_inputs=True,
                enable_audio=False,
                enable_clipboard=True,
            )
            save_config(original, cfg_path)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded, original)
            self.assertEqual(loaded.udp_port, 51001)
            self.assertEqual(loaded.audio_port, 51002)
            self.assertEqual(loaded.input_port, 51003)

    def test_grid_config_and_neighbor_routing(self) -> None:
        grid = {
            "1,2": "HOST",
            "1,1": "CLIENTE-1",
            "0,2": "CLIENTE-2",
            "0,1": "CLIENTE-3",
        }
        self.assertEqual(find_grid_neighbor(grid, "HOST", "left"), "CLIENTE-1")
        self.assertEqual(find_grid_neighbor(grid, "HOST", "up"), "CLIENTE-2")
        self.assertIsNone(find_grid_neighbor(grid, "HOST", "right"))
        self.assertEqual(find_grid_neighbor(grid, "CLIENTE-1", "up"), "CLIENTE-3")
        self.assertEqual(find_grid_neighbor(grid, "CLIENTE-3", "right"), "CLIENTE-2")
        self.assertEqual(find_grid_neighbor(grid, "CLIENTE-2", "down"), "HOST")

        monitors = list_monitors()
        self.assertGreaterEqual(len(monitors), 1)
        self.assertGreater(monitors[0].width, 0)
        self.assertGreater(monitors[0].height, 0)

    def test_logger_filters_file_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "flow.log"
            logger = FlowLogger(log_level="WARNING", log_path=log_path)
            logger.log("mensagem info", level="INFO")
            logger.log("mensagem erro", level="ERROR")
            self.assertEqual(len(logger.get_lines()), 2)
            content = log_path.read_text(encoding="utf-8")
            self.assertNotIn("mensagem info", content)
            self.assertIn("mensagem erro", content)


class TestHotkeys(unittest.TestCase):
    def test_parse_and_f13_to_f22_mapping(self) -> None:
        mods, key = parse_key_combo("Ctrl+Alt+F13")
        self.assertEqual(mods, frozenset({"Ctrl", "Alt"}))
        self.assertEqual(key, "F13")

        for n in range(13, 23):
            name = f"F{n}"
            vk = key_name_to_vk(name)
            self.assertIsNotNone(vk)
            self.assertEqual(vk_to_key_name(vk), name)  # type: ignore[arg-type]

        self.assertTrue(hotkey_matches_event("Ctrl+Alt+F13", {"Ctrl", "Alt"}, "F13"))
        self.assertFalse(hotkey_matches_event("Ctrl+Alt+F13", {"Ctrl"}, "F13"))
        self.assertTrue(hotkey_matches_event("Mouse4", set(), "MOUSE4"))

        # Teclas OEM/pontuação (ABNT2 e US): ' e `
        self.assertIsNotNone(vk_to_key_name(0xC0))
        self.assertIsNotNone(vk_to_key_name(0xDE))
        self.assertTrue(hotkey_matches_event("Ctrl+'", {"Ctrl"}, "'"))
        self.assertTrue(hotkey_matches_event("Ctrl+`", {"Ctrl"}, "`"))
        self.assertTrue(hotkey_matches_event("Ctrl+'", {"Ctrl"}, "`"))

        # Combinação só de modificadores (ex.: Alt+Shift)
        self.assertTrue(hotkey_matches_event("Alt+Shift", {"Alt", "Shift"}, "Shift"))
        self.assertTrue(hotkey_matches_event("Alt+Shift", {"Alt", "Shift"}, "Alt"))
        self.assertFalse(hotkey_matches_event("Alt+Shift", {"Alt"}, "Alt"))

        self.assertTrue(screen_allowed([], "CLIENTE-2"))
        self.assertTrue(screen_allowed(["CLIENTE-2"], "CLIENTE-2"))
        self.assertFalse(screen_allowed(["CLIENTE-2"], "HOST"))

    def test_input_host_hotkey_actions_lock_and_target_key(self) -> None:
        sent_local: list[tuple[int, bool]] = []
        host = InputHost(input_port=0, host_name="PC-HOST")
        host._active_idx = -1
        host._local_backend = mock.Mock()
        host._local_backend.key.side_effect = lambda vk, scan, ext, down: sent_local.append((vk, down))
        host._local_backend.flush.return_value = 0

        host.set_hotkeys([
            {
                "id": "hk1",
                "trigger": "F14",
                "only_when_on": [],
                "actions": [
                    {
                        "type": "key_tap",
                        "key": "F13",
                        "target_screens": ["PC-HOST"],
                        "trigger_on": "press",
                    }
                ],
            },
            {
                "id": "hk2",
                "trigger": "F15",
                "only_when_on": ["CLIENTE-2"],
                "actions": [
                    {
                        "type": "lock_cursor",
                        "lock_mode": "toggle",
                        "trigger_on": "press",
                    }
                ],
            },
        ])

        # F14 anywhere -> presses and releases F13 on PC-HOST
        matched = host._try_trigger_hotkeys("F14", True)
        self.assertTrue(matched)
        f13_vk = key_name_to_vk("F13")
        self.assertEqual(sent_local, [(f13_vk, True), (f13_vk, False)])

        # F15 restricted to CLIENTE-2 must NOT trigger on PC-HOST
        self.assertFalse(host._try_trigger_hotkeys("F15", True))
        self.assertFalse(host._cursor_locked)

    def test_input_host_async_hotkey_worker_stress(self) -> None:
        sent_local: list[tuple[int, bool]] = []
        done = threading.Event()
        host = InputHost(input_port=0, host_name="PC-HOST")
        host._active_idx = -1
        host._local_backend = mock.Mock()

        def _record(vk: int, scan: int, ext: bool, down: bool) -> None:
            sent_local.append((vk, down))
            if len(sent_local) >= 20:
                done.set()

        host._local_backend.key.side_effect = _record
        host._local_backend.flush.return_value = 0
        host.set_hotkeys([
            {
                "id": "hk_ctrl1",
                "trigger": "Ctrl+1",
                "only_when_on": [],
                "actions": [
                    {
                        "type": "key_tap",
                        "key": "G",
                        "target_screens": ["PC-HOST"],
                        "trigger_on": "press",
                    }
                ],
            }
        ])
        worker = threading.Thread(target=host._action_worker_loop, daemon=True)
        worker.start()
        try:
            for _ in range(10):
                self.assertTrue(
                    host._try_trigger_hotkeys("1", True, dispatch_async=True, mods={"Ctrl"})
                )
            self.assertTrue(done.wait(timeout=3.0))
            self.assertEqual(len(sent_local), 20)
        finally:
            host._stop_event.set()
            host._action_queue.put(None)
            worker.join(timeout=2.0)

    def test_switch_to_screen_and_lock_cursor_on_client2(self) -> None:
        host = InputHost(input_port=0, host_name="PC-HOST")
        host._host_x, host._host_y, host._host_w, host._host_h = 0, 0, 1920, 1080
        host._center_x, host._center_y = 960, 540

        s1 = mock.Mock()
        s1.hostname = "CLIENTE-1"
        s1.ip = "10.0.0.1"
        s1.width = 1280
        s1.height = 720
        s2 = mock.Mock()
        s2.hostname = "CLIENTE-2"
        s2.ip = "10.0.0.2"
        s2.width = 1920
        s2.height = 1080
        host._screens = [s1, s2]

        with mock.patch("flow.input_kvm.user32.SetCursorPos"), mock.patch(
            "flow.input_kvm._hide_system_cursor"
        ), mock.patch("flow.input_kvm._restore_system_cursor"):
            # Teleporta direto para CLIENTE-2
            host._execute_hotkey_action(
                {"type": "switch_to_screen", "target_screen": "CLIENTE-2"}
            )
            self.assertEqual(host._active_idx, 1)
            self.assertEqual((host._remote_x, host._remote_y), (960, 540))
            s2.enqueue.assert_any_call(pack_input_event(EV_ENTER, 960, 540))

            # Ativa travar cursor na tela (CLIENTE-2)
            host._execute_hotkey_action({"type": "lock_cursor", "lock_mode": "on"})
            self.assertTrue(host._cursor_locked)

            # Tenta sair pela borda esquerda (sem grade!) -> permanece travado no CLIENTE-2
            host._remote_x = 0
            host._remote_y = 540
            host._handle_mouse_event(
                WM_MOUSEMOVE, MSLLHOOKSTRUCT(pt=POINT(host._center_x - 200, host._center_y))
            )
            self.assertEqual(host._active_idx, 1)
            self.assertEqual(host._remote_x, 0)

            # Desativa trava e volta para o Host via switch_to_screen
            host._execute_hotkey_action({"type": "lock_cursor", "lock_mode": "off"})
            self.assertFalse(host._cursor_locked)
            host._execute_hotkey_action(
                {"type": "switch_to_screen", "target_screen": "PC-HOST"}
            )
            self.assertEqual(host._active_idx, -1)

    def test_hotkey_action_mouse_buttons_host_and_client(self) -> None:
        self.assertEqual(mouse_name_to_button("MOUSE1"), 1)
        self.assertEqual(mouse_name_to_button("MOUSE5"), 5)

        host = InputHost(input_port=0, host_name="PC-HOST")
        btns_local: list[tuple[int, bool]] = []
        host._local_backend = mock.Mock()
        host._local_backend.button.side_effect = lambda b, d: btns_local.append((b, d))
        host._local_backend.flush.return_value = 0

        s1 = mock.Mock()
        s1.hostname = "CLIENTE-1"
        s1.ip = "10.0.0.1"
        host._screens = [s1]

        host._execute_hotkey_action({
            "type": "key_tap",
            "key": "MOUSE4",
            "target_screens": ["PC-HOST"],
        })
        self.assertEqual(btns_local, [(4, True), (4, False)])

        host._execute_hotkey_action({
            "type": "key_tap",
            "key": "MOUSE2",
            "target_screens": ["CLIENTE-1"],
        })
        s1.enqueue.assert_any_call(pack_input_event(EV_MOUSE_BTN, 2, 1))
        s1.enqueue.assert_any_call(pack_input_event(EV_MOUSE_BTN, 2, 0))


class TestVersionCheck(unittest.TestCase):
    def test_hello_identity_encode_decode_and_legacy(self) -> None:
        packed = encode_hello_identity("PC-CLIENTE", APP_VERSION)
        self.assertEqual(decode_hello_identity(packed), ("PC-CLIENTE", APP_VERSION))
        # Legacy client without version suffix
        self.assertEqual(decode_hello_identity("PC-ANTIGO"), ("PC-ANTIGO", ""))

    def test_service_detects_mismatched_client_versions(self) -> None:
        mgr = FlowServiceManager()
        mgr._active_role = "host"
        mgr._clip_host = mock.Mock()
        mgr._clip_host.get_client_versions.return_value = {
            "PC-OK": APP_VERSION,
            "PC-OLD": "0.9.0",
        }
        mgr._input_host = mock.Mock()
        mgr._input_host.get_client_versions.return_value = {
            "PC-OK": APP_VERSION,
            "PC-LEGACY": "desconhecida",
        }

        status = mgr.get_version_status()
        self.assertEqual(status["host_version"], APP_VERSION)
        self.assertIn("PC-OLD", status["mismatched_clients"])
        self.assertIn("PC-LEGACY", status["mismatched_clients"])
        self.assertNotIn("PC-OK", status["mismatched_clients"])

    def test_updater_version_comparison(self) -> None:
        self.assertEqual(parse_version("v1.3.2"), (1, 3, 2))
        self.assertTrue(is_newer_version("v1.4.0", "1.3.2"))
        self.assertTrue(is_newer_version("v1.3.3", "1.3.2"))
        self.assertFalse(is_newer_version("v1.3.2", "1.3.2"))
        self.assertFalse(is_newer_version("v1.2.9", "1.3.2"))


if __name__ == "__main__":
    unittest.main()
