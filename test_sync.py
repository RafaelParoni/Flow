"""Automated tests for Syncs protocol, discovery, and Windows clipboard."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

from clipboard_win import ClipboardError, get_sequence_number, read_clipboard, set_files, set_text
from protocol import (
    HEADER_STRUCT,
    MAGIC,
    ProtocolError,
    TYPE_FILES,
    TYPE_IMAGE,
    TYPE_TEXT,
    VERSION,
    receive_message,
    send_files,
    send_image,
    send_text,
)
from sync_clipboard import ClipboardSyncNode, parse_peer_arg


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

    def test_text_roundtrip(self) -> None:
        client, conn = self._tcp_pair()
        sender_id = uuid.uuid4().bytes
        sample = "Olá PC 2! Teste de acentuação e quebra\nde linha."

        with tempfile.TemporaryDirectory() as tmp:
            t = threading.Thread(target=send_text, args=(client, sender_id, sample))
            t.start()
            got_id, msg_type, data = receive_message(conn, Path(tmp))
            t.join()

        client.close()
        conn.close()

        self.assertEqual(got_id, sender_id)
        self.assertEqual(msg_type, TYPE_TEXT)
        self.assertEqual(data, sample)

    def test_image_roundtrip(self) -> None:
        client, conn = self._tcp_pair()
        sender_id = uuid.uuid4().bytes
        sample_dib = b"\x28\x00\x00\x00" + bytes(range(256)) * 600

        with tempfile.TemporaryDirectory() as tmp:
            t = threading.Thread(target=send_image, args=(client, sender_id, sample_dib))
            t.start()
            got_id, msg_type, data = receive_message(conn, Path(tmp))
            t.join()

        client.close()
        conn.close()

        self.assertEqual(got_id, sender_id)
        self.assertEqual(msg_type, TYPE_IMAGE)
        self.assertEqual(data, sample_dib)

    def test_files_and_folders_roundtrip(self) -> None:
        client, conn = self._tcp_pair()
        sender_id = uuid.uuid4().bytes

        with tempfile.TemporaryDirectory() as src_tmp, tempfile.TemporaryDirectory() as dst_tmp:
            src = Path(src_tmp)
            file1 = src / "documento.txt"
            file1.write_bytes(b"conteudo do arquivo 1\n" * 100)

            folder = src / "minha_pasta"
            (folder / "sub").mkdir(parents=True)
            (folder / "sub" / "dados.bin").write_bytes(bytes(range(256)) * 50)
            (folder / "vazia").mkdir()

            t = threading.Thread(
                target=send_files,
                args=(client, sender_id, [str(file1), str(folder)]),
            )
            t.start()
            got_id, msg_type, data = receive_message(conn, Path(dst_tmp))
            t.join()

            client.close()
            conn.close()

            self.assertEqual(got_id, sender_id)
            self.assertEqual(msg_type, TYPE_FILES)
            received_paths = [Path(p) for p in data]  # type: ignore[arg-type]
            self.assertEqual(len(received_paths), 2)

            recv_file1 = Path(dst_tmp) / "documento.txt"
            recv_bin = Path(dst_tmp) / "minha_pasta" / "sub" / "dados.bin"
            recv_empty = Path(dst_tmp) / "minha_pasta" / "vazia"

            self.assertTrue(recv_file1.is_file())
            self.assertEqual(recv_file1.read_bytes(), file1.read_bytes())
            self.assertTrue(recv_bin.is_file())
            self.assertEqual(recv_bin.read_bytes(), (folder / "sub" / "dados.bin").read_bytes())
            self.assertTrue(recv_empty.is_dir())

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


class TestSyncNode(unittest.TestCase):
    def test_parse_peer_arg(self) -> None:
        self.assertEqual(parse_peer_arg("192.168.1.10", 50505), ("192.168.1.10", 50505))
        self.assertEqual(parse_peer_arg("192.168.1.10:6000", 50505), ("192.168.1.10", 6000))

    def test_node_to_node_transfer_loopback(self) -> None:
        received_events: list[tuple[str, object]] = []
        done = threading.Event()

        def fake_set_text(text: str) -> int:
            received_events.append(("text", text))
            done.set()
            return 999

        def fake_set_files(paths: list[str]) -> int:
            received_events.append(("files", paths))
            done.set()
            return 1000

        def fake_set_image(dib_bytes: bytes) -> int:
            received_events.append(("image", dib_bytes))
            done.set()
            return 1001

        with (
            mock.patch("sync_clipboard.set_text", side_effect=fake_set_text),
            mock.patch("sync_clipboard.set_files", side_effect=fake_set_files),
            mock.patch("sync_clipboard.set_image_dib", side_effect=fake_set_image),
        ):
            s1 = socket.socket()
            s1.bind(("127.0.0.1", 0))
            port1 = s1.getsockname()[1]
            s1.close()

            s2 = socket.socket()
            s2.bind(("127.0.0.1", 0))
            port2 = s2.getsockname()[1]
            s2.close()

            node1 = ClipboardSyncNode(
                tcp_port=port1,
                manual_peer=("127.0.0.1", port2),
                enable_discovery=False,
            )
            node2 = ClipboardSyncNode(
                tcp_port=port2,
                manual_peer=("127.0.0.1", port1),
                enable_discovery=False,
            )
            node2._start_tcp_server()
            try:
                node1._send_to_one_peer("127.0.0.1", port2, "text", "Copiado do PC 1")
                self.assertTrue(done.wait(timeout=3.0))
                self.assertEqual(received_events[-1], ("text", "Copiado do PC 1"))

                done.clear()
                with tempfile.TemporaryDirectory() as tmp:
                    f = Path(tmp) / "teste.txt"
                    f.write_text("ola", encoding="utf-8")
                    node1._send_to_one_peer("127.0.0.1", port2, "files", [str(f)])
                    self.assertTrue(done.wait(timeout=3.0))
                    kind, paths = received_events[-1]
                    self.assertEqual(kind, "files")
                    self.assertEqual(len(paths), 1)  # type: ignore[arg-type]
                    self.assertEqual(Path(paths[0]).read_text(encoding="utf-8"), "ola")  # type: ignore[index]

                done.clear()
                node1._send_to_one_peer("127.0.0.1", port2, "image", b"DIBDATA123")
                self.assertTrue(done.wait(timeout=3.0))
                self.assertEqual(received_events[-1], ("image", b"DIBDATA123"))
            finally:
                node1.stop()
                node2.stop()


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
                seq1 = set_text("Syncs Teste 123 - Olá!")
            except ClipboardError as exc:
                self.skipTest(f"Escrita na área de transferência bloqueada pelo ambiente: {exc}")
                return

            self.assertEqual(get_sequence_number(), seq1)
            kind, data = read_clipboard()  # type: ignore[misc]
            self.assertEqual(kind, "text")
            self.assertEqual(data, "Syncs Teste 123 - Olá!")

            with tempfile.TemporaryDirectory() as tmp:
                f1 = Path(tmp) / "a.txt"
                f1.write_text("a", encoding="utf-8")
                seq2 = set_files([str(f1)])
                self.assertEqual(get_sequence_number(), seq2)
                kind2, data2 = read_clipboard()  # type: ignore[misc]
                self.assertEqual(kind2, "files")
                self.assertEqual(data2, [str(f1)])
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


if __name__ == "__main__":
    unittest.main()
