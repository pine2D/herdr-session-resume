#!/usr/bin/env python3
"""herdr_resume 回归测试：参数过滤与条目生命周期。不连接真实 herdr-core，不读真实会话。"""

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import herdr_resume as hr  # noqa: E402

BOOT = "boot-1"


class FilterArgsTest(unittest.TestCase):
    def test_claude_keeps_whitelist_and_drops_prompt_and_resume(self):
        kept, dropped, _ = hr.filter_args("claude", [
            "claude", "--model", "opus", "--permission-mode=auto", "-r", "old", "fix bug", "-c"])
        self.assertEqual(kept, ["--model", "opus", "--permission-mode=auto"])
        self.assertIn("fix bug", dropped)
        self.assertIn("-c", dropped)
        self.assertNotIn("old", kept)

    def test_dangerous_dropped_unless_allowed(self):
        argv = ["claude", "--dangerously-skip-permissions", "--permission-mode", "bypassPermissions"]
        kept, dropped, _ = hr.filter_args("claude", argv)
        self.assertEqual(kept, [])
        self.assertEqual(dropped, argv[1:])
        kept, _, _ = hr.filter_args("claude", argv, allow_dangerous=True)
        self.assertEqual(kept, argv[1:])
        kept, dropped, _ = hr.filter_args("codex", ["codex", "--yolo", "-s", "danger-full-access", "-m", "x"])
        self.assertEqual(kept, ["-m", "x"])

    def test_codex_resume_subcommand_and_cd(self):
        sid = "01a19d1b-7d4c-79d2-80c8-6014046f639d"
        kept, _, values = hr.filter_args("codex", ["codex", "resume", sid, "--no-daemon", "-C", "sub", "-c", "a=1"])
        self.assertEqual(kept, ["--no-daemon", "-c", "a=1"])
        self.assertEqual(values["resume_id"], sid)
        self.assertEqual(hr.codex_cwd({"cwd": "/w"}, values), "/w/sub")
        self.assertEqual(
            hr.resume_command("codex", sid, kept, False),
            ["codex", "resume", sid, "--no-daemon", "-c", "a=1"],
        )

        # 选项在前、resume 在后（codex -m gpt-5.4 resume <id>）同样能识别 resume_id
        kept2, dropped2, values2 = hr.filter_args("codex", ["codex", "-m", "gpt-5.4", "resume", sid, "--no-daemon"])
        self.assertEqual(kept2, ["-m", "gpt-5.4", "--no-daemon"])
        self.assertEqual(dropped2, [])
        self.assertEqual(values2["resume_id"], sid)

    def test_codex_standalone_no_daemon_carried_over(self):
        sid = "01a19d1b-7d4c-79d2-80c8-6014046f639d"
        kept, dropped, _ = hr.filter_args("codex", ["codex", "--no-daemon", "-m", "gpt-5.4", "initial prompt"])
        self.assertEqual(kept, ["--no-daemon", "-m", "gpt-5.4"])
        self.assertIn("initial prompt", dropped)
        self.assertEqual(
            hr.resume_command("codex", sid, kept, False),
            ["codex", "resume", sid, "--no-daemon", "-m", "gpt-5.4"],
        )

    def test_resume_commands(self):
        self.assertEqual(hr.resume_command("claude", "S", ["--model", "m"], False),
                         ["claude", "--resume", "S", "--model", "m"])
        self.assertEqual(hr.resume_command("codex", "S", [], True), ["codex", "resume"])
        self.assertEqual(hr.resume_command("pi", "S", [], False), ["pi", "--session", "S"])
        self.assertEqual(hr.resume_command("agy", "S", ["--model", "pro"], False),
                         ["agy", "--conversation", "S", "--model", "pro"])

    def test_agy_keeps_whitelist_and_sanitizes_prompts_and_bools(self):
        sid = "f2ae2596-9d21-4f6b-8837-2726ed35414b"
        kept, dropped, _ = hr.filter_args("agy", [
            "agy", "-model", "pro", "--effort=high", "--mode", "auto",
            "--add-dir", "/a", "--add-dir", "/b", "--project", "p1", "--agent", "main",
            "--sandbox=T", "-r", sid, "--i", "--secret-prompt", "-i", "--",
            "--log-file", "/tmp/agy.log", "--remote-control", "--", "--secret-after-dd",
        ])
        self.assertEqual(kept, [
            "--model", "pro", "--effort=high", "--mode", "auto",
            "--add-dir", "/a", "--add-dir", "/b", "--project", "p1", "--agent", "main",
            "--sandbox",
        ])
        names = hr.dropped_names(dropped)
        self.assertIn("--remote-control", names)
        self.assertIn("<positional/value>", names)
        for secret in ("--secret-prompt", "--secret-after-dd", "/tmp/agy.log", sid):
            self.assertNotIn(secret, kept)
            self.assertNotIn(secret, names)

        # --sandbox=false 及先真后假均不得保留
        kept, dropped, _ = hr.filter_args("agy", ["agy", "--sandbox=true", "--sandbox=false"])
        self.assertEqual(kept, [])
        self.assertIn("--sandbox", hr.dropped_names(dropped))

        # 危险参数默认丢弃；允许时也遵循后值覆盖前值
        kept, dropped, _ = hr.filter_args("agy", ["agy", "--dangerously-skip-permissions"])
        self.assertEqual(kept, [])
        self.assertIn("--dangerously-skip-permissions", hr.dropped_names(dropped))
        kept, _, _ = hr.filter_args("agy", ["agy", "--dangerously-skip-permissions"], allow_dangerous=True)
        self.assertEqual(kept, ["--dangerously-skip-permissions"])
        kept, _, _ = hr.filter_args(
            "agy",
            ["agy", "--dangerously-skip-permissions=true", "--dangerously-skip-permissions=false"],
            allow_dangerous=True,
        )
        self.assertEqual(kept, [])


class AgyClassifyAndResolveTest(unittest.TestCase):
    UID1 = "07558199-683c-4df1-8fa9-05a1812659de"
    UID2 = "99355128-7432-493d-9268-3ddfaf113e67"

    def test_classify_excludes_non_interactive_remote_and_settings(self):
        for argv in (
            ["agy"],
            ["/home/u/.local/bin/agy", "--model", "pro"],
            ["agy", "--remote-agent=false"],
            ["agy", "-i", "--settings"],
            ["agy", "-v", "1"],
        ):
            self.assertEqual(hr.classify({"name": "agy", "argv": argv}), "agy", argv)
        for argv in (
            [],
            [None],
            ["agy", "-p", "hi"],
            ["agy", "--p", "hi"],
            ["agy", "--print=hi"],
            ["agy", "--prompt", "hi"],
            ["agy", "--input-format", "stream-json"],
            ["agy", "--output-format=json"],
            ["agy", "--json-schema", "{}"],
            ["agy", "--remote-agent"],
            ["agy", "--remote-agent=true"],
            ["agy", "--settings", "/tmp/strict.json"],
            ["agy", "-v", "1", "--settings", "{}"],
        ):
            self.assertIsNone(hr.classify({"name": "agy", "argv": argv}), argv)

    def _make_fake_proc_lock(self, proc_root: Path, data_dir: Path, pid: int, fd_num: str,
                             cid: str, *, create_db=True, lock_pid=None, lock_mode="WRITE",
                             override_ino=None, target_suffix=""):
        presence = data_dir / "presence"
        presence.mkdir(parents=True, exist_ok=True)
        lock_file = presence / f"{cid}.lock"
        lock_file.write_text("")
        if create_db:
            convs = data_dir / "conversations"
            convs.mkdir(parents=True, exist_ok=True)
            (convs / f"{cid}.db").write_bytes(b"sqlite")
        st = lock_file.stat()
        dev_ino = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{override_ino or st.st_ino}"
        fd_dir = proc_root / str(pid) / "fd"
        fdinfo_dir = proc_root / str(pid) / "fdinfo"
        fd_dir.mkdir(parents=True, exist_ok=True)
        fdinfo_dir.mkdir(parents=True, exist_ok=True)
        target = str(lock_file.resolve()) + target_suffix
        os.symlink(target, fd_dir / fd_num)
        lp = pid if lock_pid is None else lock_pid
        (fdinfo_dir / fd_num).write_text(
            f"pos:\t0\nflags:\t0100002\nlock:\t1: FLOCK  ADVISORY  {lock_mode} {lp} {dev_ino} 0 EOF\n"
        )
        return lock_file

    def test_resolve_agy_lock_verification_and_edge_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            proc_root = tmp / "proc"
            real_data = tmp / "real-agy"
            link_data = tmp / "link-agy"
            real_data.mkdir()
            os.symlink(real_data, link_data)

            # 1) 经软链数据目录解析唯一写锁 + 对应 .db
            self._make_fake_proc_lock(proc_root, real_data, 200, "14", self.UID1)
            with mock.patch.object(hr, "PROC_ROOT", proc_root), \
                    mock.patch.object(hr, "agy_data_dir", lambda: link_data), \
                    mock.patch.object(hr, "proc_start", lambda p: 42 if p == 200 else None):
                got = hr.resolve_agy({"pid": 200, "cwd": "/proj"}, {})
                self.assertEqual(got, {"session_id": self.UID1, "cwd": "/proj", "agent_start": 42})

                # 2) 缺 conversations/<id>.db 不录
                (real_data / "conversations" / f"{self.UID1}.db").unlink()
                self.assertIsNone(hr.resolve_agy({"pid": 200, "cwd": "/proj"}, {}))
                (real_data / "conversations" / f"{self.UID1}.db").write_bytes(b"sqlite")

                # 3) 多锁（>1 UUID）fail-closed
                self._make_fake_proc_lock(proc_root, real_data, 200, "15", self.UID2)
                self.assertIsNone(hr.resolve_agy({"pid": 200, "cwd": "/proj"}, {}))
                (proc_root / "200" / "fd" / "15").unlink()

                # 4) fdinfo dev:ino 不匹配（FD 号复用竞态）/ 非 WRITE / 锁主 PID 不符 / deleted 均拒绝
                self._make_fake_proc_lock(proc_root, real_data, 201, "10", self.UID1, override_ino=999999999)
                self._make_fake_proc_lock(proc_root, real_data, 202, "10", self.UID1, lock_mode="READ")
                self._make_fake_proc_lock(proc_root, real_data, 203, "10", self.UID1, lock_pid=999)
                self._make_fake_proc_lock(proc_root, real_data, 204, "10", self.UID1, target_suffix=" (deleted)")
                with mock.patch.object(hr, "proc_start", lambda p: 50):
                    for bad_pid in (201, 202, 203, 204):
                        self.assertIsNone(hr.resolve_agy({"pid": bad_pid, "cwd": "/proj"}, {}), bad_pid)

                # 5) 扫描前后 proc_start 变化（PID 复用）拒绝
                starts = iter([42, 99])
                with mock.patch.object(hr, "proc_start", lambda p: next(starts)):
                    self.assertIsNone(hr.resolve_agy({"pid": 200, "cwd": "/proj"}, {}))

    def _write_fake_child(self, proc_root: Path, pid: int, ppid: int, comm: str,
                          argv: list[str], cwd: str = "/proj", start_ticks: int = 88):
        pdir = proc_root / str(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        # stat: pid (comm) state ppid ... field[21]=starttime (after ') ' index 19)
        tail = ["S", str(ppid)] + ["0"] * 17 + [str(start_ticks), "0", "0"]
        (pdir / "stat").write_text(f"{pid} ({comm}) " + " ".join(tail) + "\n")
        (pdir / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        cwd_link = pdir / "cwd"
        if cwd_link.exists() or cwd_link.is_symlink():
            cwd_link.unlink()
        os.symlink(cwd, cwd_link)

    def test_unwrap_prompt_suggest_agy_and_codex_launchers(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            proc_root = tmp / "proc"
            data_dir = tmp / "agy-data"
            data_dir.mkdir()

            # 1) agy-launch 穿透到真实 agy 子进程并核验子进程持有的 presence 写锁
            self._write_fake_child(proc_root, 300, 100, "python3",
                                   ["python3", "/usr/local/bin/prompt-suggest", "agy-launch", "--", "--model", "pro"],
                                   cwd="/work/repo", start_ticks=50)
            self._write_fake_child(proc_root, 301, 300, "agy",
                                   ["/usr/local/bin/agy", "--model", "pro"],
                                   cwd="/work/repo", start_ticks=55)
            self._make_fake_proc_lock(proc_root, data_dir, 301, "9", self.UID1)

            starts = {100: 10, 300: 50, 301: 55, 400: 60, 401: 61, 402: 62}
            with mock.patch.object(hr, "PROC_ROOT", proc_root), \
                    mock.patch.object(hr, "agy_data_dir", lambda: data_dir), \
                    mock.patch.object(hr, "boot_id", lambda: BOOT), \
                    mock.patch.object(hr, "proc_start", lambda p: starts.get(int(p))):
                detail = {
                    "pid": 100,
                    "labels": {"where": "work / chat"},
                    "foreground": {
                        "pid": 300,
                        "name": "python3",
                        "argv": ["python3", "/usr/local/bin/prompt-suggest", "agy-launch", "--", "--model", "pro"],
                        "cwd": "/work/repo",
                    },
                }
                entry = hr.build_entry("t9", detail, {})
                self.assertIsNotNone(entry)
                self.assertEqual(entry["agent"], "agy")
                self.assertEqual(entry["agent_pid"], 301)
                self.assertEqual(entry["agent_start"], 55)
                self.assertEqual(entry["session_id"], self.UID1)
                self.assertEqual(entry["command"], ["agy", "--conversation", self.UID1, "--model", "pro"])

                # 非交互参数即使走 agy-launch 也必须被排除
                non_inter = {
                    **detail["foreground"],
                    "argv": ["python3", "/usr/local/bin/prompt-suggest", "agy-launch", "--", "-p", "hi"],
                }
                self.assertIsNone(hr.classify(non_inter))

                # 2) codex-launch 同时存在 app-server 与 --remote TUI 子进程：跳过 app-server 并还原用户级参数
                sid = "01a19d1b-7d4c-79d2-80c8-6014046f639d"
                self._write_fake_child(proc_root, 400, 100, "python3",
                                       ["python3", "-B", "/bin/prompt-suggest", "codex-launch", "--", "resume", sid, "-m", "gpt-5.4"],
                                       cwd="/work/repo", start_ticks=60)
                self._write_fake_child(proc_root, 401, 400, "codex",
                                       ["/bin/codex", "app-server", "--listen", "unix:///tmp/ps.sock"],
                                       cwd="/work/repo", start_ticks=61)
                self._write_fake_child(proc_root, 402, 400, "codex",
                                       ["/bin/codex", "resume", sid, "--remote", "unix:///tmp/ps.sock", "-m", "gpt-5.4"],
                                       cwd="/work/repo", start_ticks=62)
                codex_detail = {
                    "pid": 100,
                    "labels": {},
                    "foreground": {
                        "pid": 400,
                        "name": "python3",
                        "argv": ["python3", "-B", "/bin/prompt-suggest", "codex-launch", "--", "resume", sid, "-m", "gpt-5.4"],
                        "cwd": "/work/repo",
                    },
                }
                with mock.patch.object(hr, "codex_state_db", lambda: None):
                    c_entry = hr.build_entry("t10", codex_detail, {"/work/repo": 1})
                self.assertIsNotNone(c_entry)
                self.assertEqual(c_entry["agent"], "codex")
                self.assertEqual(c_entry["agent_pid"], 402)
                self.assertEqual(c_entry["agent_start"], 62)
                self.assertEqual(c_entry["command"], ["codex", "resume", sid, "-m", "gpt-5.4"])

    def test_codex_explicit_resume_conflict_remote_skip_and_cwd_inherit_guard(self):
        import sqlite3

        sid_a = "01a19d1b-7d4c-79d2-80c8-6014046f639a"
        sid_b = "01a19d1b-7d4c-79d2-80c8-6014046f639b"
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state_5.sqlite"
            con = sqlite3.connect(db_path)
            con.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT, archived INTEGER, source TEXT, updated_at INTEGER, updated_at_ms INTEGER)"
            )
            con.execute("INSERT INTO threads VALUES (?, '/work/repo', 0, 'cli', 100, 100000)", (sid_a,))
            con.execute("INSERT INTO threads VALUES (?, '/work/repo', 0, 'vscode', 250, 250000)", (sid_b,))
            con.commit()
            con.close()

            with mock.patch.object(hr, "codex_state_db", lambda: db_path), \
                    mock.patch.object(hr, "proc_start_epoch_ms", lambda _pid: 200000), \
                    mock.patch.object(hr, "proc_start", lambda p: int(p) * 10), \
                    mock.patch.object(hr, "boot_id", lambda: BOOT):
                # 1) 显式 resume A（含选项位于 resume 与 UUID 之间的合法顺序）但同目录另一终端更新了 B：标为 ambiguous，不静默串到 B
                for argv in (
                    ["codex", "resume", sid_a, "--no-daemon"],
                    ["codex", "resume", "-m", "gpt-5.4", sid_a],
                    ["codex", "resume", "--no-daemon", sid_a],
                    ["codex", "-m", "gpt-5.4", "resume", "--no-daemon", sid_a],
                    ["codex", "resume", "--no-daemon"],
                ):
                    d_conflict = {
                        "pid": 10,
                        "labels": {},
                        "foreground": {"pid": 20, "name": "codex", "argv": argv, "cwd": "/work/repo"},
                    }
                    ent = hr.build_entry("t1", d_conflict, {"/work/repo": 1})
                    self.assertIsNotNone(ent, argv)
                    self.assertTrue(ent["ambiguous"], argv)
                    expected_cmd = ["codex", "resume", *[a for a in argv[1:] if a not in ("resume", sid_a)]]
                    self.assertEqual(ent["command"], expected_cmd, argv)

                # 2) 用户手工传 --remote 连接远端时，不绑定本地 SQLite 会话
                d_remote = {
                    "pid": 10,
                    "labels": {},
                    "foreground": {"pid": 21, "name": "codex", "argv": ["codex", "--remote", "ws://10.0.0.2:9000"], "cwd": "/work/repo"},
                }
                self.assertIsNone(hr.build_entry("t2", d_remote, {"/work/repo": 1}))

                # 3) inherit_entry：仅 claimed 恢复或同进程延续且同目录可继承；未认领的新 PID、跨目录、--remote 一律拒绝，且 snapshot 立即作废旧条目
                old_claimed = {"version": hr.VERSION, "agent": "codex", "cwd": "/work/old", "session_id": sid_a, "claimed": True, "agent_pid": 20, "agent_start": 200, "command": ["codex", "resume", sid_a]}
                d_new_cwd = {
                    "pid": 10,
                    "foreground": {"pid": 22, "name": "codex", "argv": ["codex"], "cwd": "/work/new"},
                }
                self.assertIsNone(hr.inherit_entry(old_claimed, d_new_cwd))
                d_same_sub = {
                    "pid": 10,
                    "foreground": {"pid": 22, "name": "codex", "argv": ["codex", "-C", "old"], "cwd": "/work"},
                }
                self.assertIsNotNone(hr.inherit_entry(old_claimed, d_same_sub))
                old_unclaimed = {**old_claimed, "claimed": False, "shell_pid": 10, "shell_start": 100, "boot_id": BOOT}
                self.assertIsNone(hr.inherit_entry(old_unclaimed, d_same_sub), "同 shell 链内未认领的新 PID 不得继承旧会话")

                # 同一条 shell 命令链内从本地会话切到 --remote / 新 cwd / 无记录新 PID 时，cmd_snapshot 必须作废旧快照防止重启误认领
                state_root = Path(tmp) / "state"
                for follow_fg in (
                    {"pid": 30, "name": "codex", "argv": ["codex", "--remote", "ws://10.0.0.2:9000"], "cwd": "/work/repo"},
                    {"pid": 31, "name": "codex", "argv": ["codex"], "cwd": "/work/unindexed"},
                    {"pid": 32, "name": "codex", "argv": ["codex"], "cwd": "/work/empty-same"},
                ):
                    fake_hc = lambda *a, fg=follow_fg: (
                        {"terminals": [{"address": "t1", "state": "live"}]}
                        if a[0] == "ls"
                        else {"address": "t1", "pid": 10, "foreground": fg, "labels": {}}
                    )
                    t1_file = state_root / "s1" / "t1.json"
                    t1_file.parent.mkdir(parents=True, exist_ok=True)
                    hr.write_atomic(t1_file, {**old_unclaimed, "cwd": "/work/empty-same"})
                    with mock.patch.dict(os.environ, {"HERDR_RESUME_STATE": str(state_root), "HC_SESSION": "s1"}), \
                            mock.patch.object(hr, "hc", fake_hc), \
                            mock.patch.object(hr, "core_running", lambda: True):
                        self.assertEqual(hr.cmd_snapshot(argparse.Namespace(dry_run=False)), 0)
                        self.assertFalse(t1_file.exists(), f"旧快照未作废: {follow_fg}")


class Fake:
    """可变的假 herdr 世界：terminals[addr] = {pid, fg: {...} | None}；procs[pid] = start。"""

    def __init__(self):
        self.terminals = {}
        self.procs = {}

    def hc(self, *args):
        if args[0] == "ls":
            return {"terminals": [{"address": a, "state": "live"} for a in self.terminals]}
        t = self.terminals[args[1]]
        fg = t["fg"] or {"argv": ["/usr/bin/zsh"], "name": "zsh", "pid": t["pid"], "cwd": "/w"}
        return {"address": args[1], "pid": t["pid"], "foreground": fg, "labels": {}}

    def proc_start(self, pid):
        return self.procs.get(pid)


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = Fake()
        patches = [
            mock.patch.dict(os.environ, {"HERDR_RESUME_STATE": self.tmp.name, "HC_SESSION": "test"}),
            mock.patch.object(hr, "hc", self.fake.hc),
            mock.patch.object(hr, "core_running", lambda: True),
            mock.patch.object(hr, "proc_start", self.fake.proc_start),
            mock.patch.object(hr, "boot_id", lambda: BOOT),
            mock.patch.dict(hr.RESOLVERS, {"claude": self.resolve}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.sessions = {}

    def tearDown(self):
        self.tmp.cleanup()

    def resolve(self, fg, values):
        sid = self.sessions.get(fg["pid"])
        return {"session_id": sid, "cwd": "/proj"} if sid else None

    def path(self, addr="t1"):
        return Path(self.tmp.name) / "test" / f"{addr}.json"

    def snapshot(self):
        self.assertEqual(hr.cmd_snapshot(argparse.Namespace(dry_run=False)), 0)

    def claim(self, shell_pid, addr="t1"):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = hr.cmd_claim(argparse.Namespace(terminal=addr, shell_pid=shell_pid, dry_run=False))
        return rc, out.getvalue().split("\0") if out.getvalue() else []

    def start_agent(self, shell=100, agent=200, sid="S1", argv=("claude", "--model", "opus")):
        self.fake.procs.update({shell: 1, agent: 2})
        self.fake.terminals["t1"] = {"pid": shell, "fg": {
            "argv": list(argv), "name": "claude", "pid": agent, "cwd": "/proj"}}
        self.sessions[agent] = sid

    def crash_and_recover(self, new_shell=300):
        self.fake.procs.clear()
        self.fake.procs[new_shell] = 9
        self.fake.terminals["t1"] = {"pid": new_shell, "fg": None}

    def test_user_exit_removes_entry(self):
        self.start_agent()
        self.snapshot()
        self.assertTrue(self.path().exists())
        self.fake.terminals["t1"]["fg"] = None
        del self.fake.procs[200]
        self.snapshot()
        self.assertFalse(self.path().exists())

    def test_recovery_is_claimed_once_and_survives_snapshot(self):
        self.start_agent()
        self.snapshot()
        self.crash_and_recover()
        self.snapshot()
        self.assertTrue(self.path().exists(), "新 shell 未认领前不能删除条目")
        rc, lines = self.claim(300)
        self.assertEqual(rc, 0)
        self.assertEqual(lines[1:], ["/proj", "claude --resume S1 --model opus", "auto"])
        self.assertEqual(self.claim(300)[0], 1, "同一 shell 不能重复认领")
        self.snapshot()
        self.assertTrue(self.path().exists(), "认领后宽限期内快照不能删除")
        entry = json.loads(self.path().read_text())
        self.assertIn('"shell_pid": 300,', self.path().read_text())
        self.assertTrue(entry["claimed"])

    def test_control_chars_and_bad_session_id_not_recorded(self):
        self.start_agent()
        with mock.patch.dict(hr.RESOLVERS, {"claude": lambda fg, v: {
                "session_id": "S1", "cwd": "/x\nrm -rf ~ #"}}):
            self.snapshot()
        self.assertFalse(self.path().exists())
        self.sessions[200] = "bad;id"
        self.snapshot()
        self.assertFalse(self.path().exists())

    def test_tampered_entry_not_claimed(self):
        self.start_agent()
        self.snapshot()
        entry = json.loads(self.path().read_text())
        entry["cwd"] = "/x\nevil"
        hr.write_atomic(self.path(), entry)
        self.crash_and_recover()
        self.assertEqual(self.claim(300)[0], 1)

    def test_dropped_values_not_persisted_and_private(self):
        self.start_agent(argv=("claude", "--model", "opus", "secret prompt", "--foo=bar"))
        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)
        hr.main(["snapshot"])
        text = self.path().read_text()
        self.assertNotIn("secret prompt", text)
        self.assertNotIn("bar", text)
        self.assertEqual(self.path().stat().st_mode & 0o077, 0)

    def test_nested_shell_cannot_claim(self):
        self.start_agent()
        self.snapshot()
        self.crash_and_recover()
        self.assertEqual(self.claim(999)[0], 1)
        self.assertTrue(self.path().exists())

    def test_live_agent_is_not_claimed(self):
        self.start_agent()
        self.snapshot()
        self.fake.procs[555] = 7
        self.fake.terminals["t1"]["pid"] = 555
        self.assertEqual(self.claim(555)[0], 1)

    def test_unresolved_agent_inherits_entry(self):
        self.start_agent()
        self.snapshot()
        self.crash_and_recover()
        self.claim(300)
        self.fake.procs[400] = 10
        self.fake.terminals["t1"]["fg"] = {"argv": ["claude"], "name": "claude", "pid": 400, "cwd": "/proj"}
        self.snapshot()
        entry = json.loads(self.path().read_text())
        self.assertEqual((entry["session_id"], entry["agent_pid"], entry["claimed"]), ("S1", 400, False))

    def test_gone_terminal_removed(self):
        self.start_agent()
        self.snapshot()
        del self.fake.terminals["t1"]
        self.snapshot()
        self.assertFalse(self.path().exists())

    def test_core_unreachable_changes_nothing(self):
        self.start_agent()
        self.snapshot()
        before = self.path().read_text()

        def boom(*_):
            raise hr.HcError("down")
        with mock.patch.object(hr, "hc", boom):
            rc = hr.cmd_snapshot(argparse.Namespace(dry_run=False, quiet=True))
        self.assertEqual(rc, 1)
        self.assertEqual(self.path().read_text(), before)

    def test_stopped_core_is_not_started(self):
        self.start_agent()
        self.snapshot()
        calls = []
        with mock.patch.object(hr, "core_running", lambda: False), \
                mock.patch.object(hr, "hc", lambda *a: calls.append(a)):
            rc = hr.cmd_snapshot(argparse.Namespace(dry_run=False, quiet=True))
        self.assertEqual((rc, calls), (1, []))
        self.assertTrue(self.path().exists())

    def test_safe_fields_rejects_empty_cwd_and_trailing_newline(self):
        self.start_agent()
        for bad in (
            {"session_id": "S1", "cwd": ""},
            {"session_id": "S1", "cwd": "relative/dir"},
            {"session_id": "S1\n", "cwd": "/proj"},
        ):
            with mock.patch.dict(hr.RESOLVERS, {"claude": lambda fg, v, b=bad: b}):
                self.snapshot()
            self.assertFalse(self.path().exists(), bad)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as fresh:
            state_root = Path(fresh) / "never-created"
            with mock.patch.dict(os.environ, {"HERDR_RESUME_STATE": str(state_root), "HC_SESSION": "test"}):
                self.start_agent()
                with mock.patch.dict(hr.RESOLVERS, {"claude": lambda fg, v: {"session_id": "bad\nid", "cwd": "/proj"}}):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        rc = hr.cmd_snapshot(argparse.Namespace(dry_run=True))
                    self.assertEqual(rc, 0)
                self.assertFalse(state_root.exists(), "--dry-run 不得创建状态目录、锁或日志")

    def test_agy_lifecycle_same_cwd_and_drop_unresolved(self):
        uid1 = "07558199-683c-4df1-8fa9-05a1812659de"
        uid2 = "99355128-7432-493d-9268-3ddfaf113e67"
        agy_sessions = {201: uid1, 202: uid2}

        def fake_agy_resolve(fg, values):
            sid = agy_sessions.get(fg["pid"])
            return {"session_id": sid, "cwd": fg["cwd"], "agent_start": self.fake.proc_start(fg["pid"])} if sid else None

        with mock.patch.dict(hr.RESOLVERS, {"agy": fake_agy_resolve}):
            # 同目录两个 agy 面板无歧义，各录各的 UUID；exec agy（fg.pid == shell_pid）不录
            self.fake.procs.update({101: 1, 201: 2, 102: 3, 202: 4, 103: 5})
            self.fake.terminals["t1"] = {"pid": 101, "fg": {"argv": ["agy"], "name": "agy", "pid": 201, "cwd": "/proj"}}
            self.fake.terminals["t2"] = {"pid": 102, "fg": {"argv": ["agy", "--model", "pro"], "name": "agy", "pid": 202, "cwd": "/proj"}}
            self.fake.terminals["t3"] = {"pid": 103, "fg": {"argv": ["agy"], "name": "agy", "pid": 103, "cwd": "/proj"}}
            self.snapshot()
            e1 = json.loads(self.path("t1").read_text())
            e2 = json.loads(self.path("t2").read_text())
            self.assertEqual((e1["session_id"], e1["ambiguous"], e1["command"]), (uid1, False, ["agy", "--conversation", uid1]))
            self.assertEqual((e2["session_id"], e2["ambiguous"], e2["command"]), (uid2, False, ["agy", "--conversation", uid2, "--model", "pro"]))
            self.assertFalse(self.path("t3").exists())

            # 稳态运行中 agy 失锁（如 /new 空界面）：不继承旧条目，直接作废
            del agy_sessions[201]
            self.snapshot()
            self.assertFalse(self.path("t1").exists(), "agy 失锁后不得保留旧会话")

            # t2 重启恢复：claim 后宽限期内 agy 刚拉起尚未加锁，条目须保留
            self.fake.procs.pop(102)
            self.fake.procs.pop(202)
            self.fake.procs[302] = 9
            self.fake.terminals["t2"] = {"pid": 302, "fg": None}
            rc, lines = self.claim(302, addr="t2")
            self.assertEqual(rc, 0)
            self.assertEqual(lines[1:], ["/proj", f"agy --conversation {uid2} --model pro", "auto"])
            self.fake.procs[402] = 10
            self.fake.terminals["t2"]["fg"] = {"argv": ["agy", "--conversation", uid2], "name": "agy", "pid": 402, "cwd": "/proj"}
            self.snapshot()
            self.assertTrue(self.path("t2").exists(), "claimed 宽限期内 agy 启动阶段不得误删")
            self.assertTrue(json.loads(self.path("t2").read_text())["claimed"])


class ZshSnippetTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parent.parent

    def test_description_is_not_expanded(self):
        """描述里的 $(...)、%F 等在 PROMPT_SUBST 下也不得展开或执行。"""
        import shutil
        import subprocess
        if not shutil.which("zsh"):
            self.skipTest("zsh 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            marker = tmp / "pwned"
            (tmp / "state" / "default").mkdir(parents=True)
            (tmp / "state" / "default" / "t1.json").write_text("{}")
            fake = tmp / "fake-claim"
            desc = f"x $(touch {marker}) %F{{red}}"
            fake.write_text("#!/bin/sh\nprintf '%s\\0%s\\0%s\\0%s' "
                            f"'{desc}' '{tmp}' 'claude --resume S1' confirm\n")
            fake.chmod(0o755)
            script = (f"setopt prompt_subst; source {self.ROOT / 'herdr-resume.zsh'}; "
                      "_herdr_resume_precmd")
            env = {**os.environ, "HC_TERMINAL_ID": "t1", "HERDR_RESUME_STATE": str(tmp / "state"),
                   "HERDR_RESUME_BIN": str(fake)}
            env.pop("HC_SESSION", None)
            out = subprocess.run(["zsh", "-f", "-i", "-c", script], capture_output=True,
                                 text=True, env=env, timeout=20)
            self.assertFalse(marker.exists(), "描述中的命令替换被执行了")
            self.assertIn("%F{red}", out.stdout + out.stderr)

    def _run_zsh_pty(self, script, env, keystrokes=b"", timeout=15):
        import pty
        import select
        import subprocess
        import time
        master, slave = pty.openpty()
        proc = subprocess.Popen(
            ["zsh", "-f", "-i", "-c", script],
            stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True,
        )
        os.close(slave)
        buf = bytearray()
        try:
            deadline = time.monotonic() + timeout
            sent = False
            while time.monotonic() < deadline:
                if not sent and keystrokes:
                    r, _, _ = select.select([master], [], [], 0.05)
                    if r:
                        chunk = os.read(master, 4096)
                        if chunk:
                            buf.extend(chunk)
                    if b"skip)" in buf or b"\xe8\xb7\xb3\xe8\xbf\x87" in buf:
                        os.write(master, keystrokes)
                        sent = True
                r, _, _ = select.select([master], [], [], 0.1)
                if r:
                    try:
                        chunk = os.read(master, 4096)
                        if not chunk:
                            break
                        buf.extend(chunk)
                    except OSError:
                        break
                elif proc.poll() is not None:
                    break
            proc.wait(timeout=5)
        finally:
            os.close(master)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        return proc.returncode, buf.decode("utf-8", errors="replace")

    def test_skip_arms_one_shot_up_for_custom_history_widget(self):
        """↑ 被第三方历史控件（如 Atuin）接管时，跳过后首次空行 ↑ 填入恢复命令并恢复原绑定。"""
        import shutil
        if not shutil.which("zsh"):
            self.skipTest("zsh 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "state" / "default").mkdir(parents=True)
            (tmp / "state" / "default" / "t1.json").write_text("{}")
            fake = tmp / "fake-claim"
            fake.write_text("#!/bin/sh\nprintf '%s\\0%s\\0%s\\0%s' "
                            f"'claude session S1' '{tmp}' 'claude --resume S1' auto\n")
            fake.chmod(0o755)
            # 模拟第三方接管 ^[[A 与 ^[OA，用真实按键字节驱动 ZLE 验证：
            # 1) 非空行输入 "draft" 后按真实 ↑ (\x1b[A) 透传原控件
            # 2) Ctrl-U 清空后空行按真实 ↑ (\x1b[A) 填入恢复命令并立即恢复原绑定
            # 3) Ctrl-U 清空后再次按真实 ↑ (\x1b[A) 走原控件
            script = (
                "bindkey -e\n"
                "typeset -g _fake_calls=0 _step=0\n"
                "_fake_atuin_up() { (( _fake_calls++ )); BUFFER=\"FROM_ATUIN_${_fake_calls}\"; }\n"
                "zle -N fake-atuin-up _fake_atuin_up\n"
                "bindkey '^[[A' fake-atuin-up\n"
                "bindkey '^[OA' fake-atuin-up\n"
                f"source {self.ROOT / 'herdr-resume.zsh'}\n"
                f"source {self.ROOT / 'herdr-resume.zsh'}\n"  # 重复 source 幂等
                "_herdr_resume_precmd\n"
                "print -r -- \"ARMED_CSI=$(bindkey -M main '^[[A')\"\n"
                "print -r -- \"ARMED_SS3=$(bindkey -M main '^[OA')\"\n"
                "print -r -- \"HIST_LAST=$(fc -ln -1)\"\n"
                "_capture_step() {\n"
                "  (( _step++ ))\n"
                "  print -r -- \"STEP_${_step}_BUF=$BUFFER\"\n"
                "  if (( _step == 2 )); then\n"
                "    print -r -- \"RESTORED_CSI=$(bindkey -M main '^[[A')\"\n"
                "    print -r -- \"RESTORED_SS3=$(bindkey -M main '^[OA')\"\n"
                "  fi\n"
                "  BUFFER=''\n"
                "  (( _step == 3 )) && zle accept-line\n"
                "}\n"
                "zle -N _capture_step\n"
                "bindkey '^X' _capture_step\n"
                "vared -p '' -c _dummy\n"
            )
            env = {
                **os.environ,
                "HC_TERMINAL_ID": "t1",
                "HERDR_RESUME_STATE": str(tmp / "state"),
                "HERDR_RESUME_BIN": str(fake),
                "HERDR_RESUME_DELAY": "5",
                "HERDR_RESUME_LANG": "en",
                "HERDR_RESUME_MODE": "auto",
            }
            env.pop("HC_SESSION", None)
            # n 跳过恢复；输入 draft + ↑ + ^X（验非空透传并清 BUFFER）；
            # 再按 ↑ + ^X（验空行填入恢复命令并恢复绑定）；再按 ↑ + ^X（验走原控件并结束）
            keys = b"ndraft\x1b[A\x18\x1b[A\x18\x1b[A\x18"
            rc, out = self._run_zsh_pty(script, env, keystrokes=keys)
            self.assertEqual(rc, 0, out)
            self.assertIn('ARMED_CSI="^[[A" _herdr_resume_up_once', out)
            self.assertIn('ARMED_SS3="^[OA" _herdr_resume_up_once', out)
            self.assertIn("HIST_LAST=claude --resume S1", out)
            self.assertIn("STEP_1_BUF=FROM_ATUIN_1", out)
            self.assertIn("STEP_2_BUF=claude --resume S1", out)
            self.assertIn('RESTORED_CSI="^[[A" fake-atuin-up', out)
            self.assertIn('RESTORED_SS3="^[OA" fake-atuin-up', out)
            self.assertIn("STEP_3_BUF=FROM_ATUIN_2", out)

    def test_skip_disarms_on_next_precmd_and_leaves_native_up_untouched(self):
        """跳过后未按 ↑ 直接进入下一轮 precmd 应自动解除包装；原生 ↑ 不被改动。"""
        import shutil
        if not shutil.which("zsh"):
            self.skipTest("zsh 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "state" / "default").mkdir(parents=True)
            (tmp / "state" / "default" / "t1.json").write_text("{}")
            fake = tmp / "fake-claim"
            fake.write_text("#!/bin/sh\nprintf '%s\\0%s\\0%s\\0%s' "
                            f"'claude session S1' '{tmp}' 'claude --resume S1' auto\n")
            fake.chmod(0o755)
            # 1) 第三方绑定下跳过后不按 ↑，下一轮 precmd 解除包装
            script_custom = (
                "bindkey -e\n"
                "_fake_atuin_up() { :; }\n"
                "zle -N fake-atuin-up _fake_atuin_up\n"
                "bindkey '^[[A' fake-atuin-up\n"
                f"source {self.ROOT / 'herdr-resume.zsh'}\n"
                "_herdr_resume_precmd\n"
                "print -r -- \"BEFORE_DISARM=$(bindkey -M main '^[[A')\"\n"
                "_herdr_resume_precmd\n"
                "print -r -- \"AFTER_DISARM=$(bindkey -M main '^[[A')\"\n"
            )
            env = {
                **os.environ,
                "HC_TERMINAL_ID": "t1",
                "HERDR_RESUME_STATE": str(tmp / "state"),
                "HERDR_RESUME_BIN": str(fake),
                "HERDR_RESUME_DELAY": "5",
                "HERDR_RESUME_LANG": "zh",
                "HERDR_RESUME_MODE": "auto",
            }
            env.pop("HC_SESSION", None)
            rc1, out1 = self._run_zsh_pty(script_custom, env, keystrokes=b"\x1b")
            self.assertEqual(rc1, 0, out1)
            self.assertIn('BEFORE_DISARM="^[[A" _herdr_resume_up_once', out1)
            self.assertIn('AFTER_DISARM="^[[A" fake-atuin-up', out1)

            # 2) 原生绑定下跳过不包装 ↑
            (tmp / "state" / "default" / "t1.json").write_text("{}")
            script_native = (
                "bindkey -e\n"
                "bindkey '^[[A' up-line-or-history\n"
                "bindkey '^[OA' up-line-or-history\n"
                f"source {self.ROOT / 'herdr-resume.zsh'}\n"
                "_herdr_resume_precmd\n"
                "print -r -- \"NATIVE_CSI=$(bindkey -M main '^[[A')\"\n"
                "print -r -- \"NATIVE_SS3=$(bindkey -M main '^[OA')\"\n"
            )
            rc2, out2 = self._run_zsh_pty(script_native, env, keystrokes=b"n")
            self.assertEqual(rc2, 0, out2)
            self.assertIn('NATIVE_CSI="^[[A" up-line-or-history', out2)
            self.assertIn('NATIVE_SS3="^[OA" up-line-or-history', out2)


class CliHelpTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parent.parent
    SECTIONS = {"en": ("Usage:", "Examples:", "Side effects:", "Exit status:"),
                "zh": ("用法：", "示例：", "副作用：", "退出状态：")}

    def run_cli(self, lang, *argv):
        import subprocess
        env = {k: v for k, v in os.environ.items()
               if k not in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "HERDR_RESUME_LANG")}
        env.update(HOME=tempfile.gettempdir() + "/hr-nohome",
                   LANG="zh_CN.UTF-8" if lang == "zh" else "C.UTF-8")
        return subprocess.run(["bash", *argv], cwd=self.ROOT, capture_output=True, text=True, env=env)

    def test_entry_and_installer_help_contract(self):
        for script in ("herdr-resume", "install.sh"):
            for lang, needles in self.SECTIONS.items():
                ok = self.run_cli(lang, script, "--help")
                self.assertEqual(ok.returncode, 0, (script, lang))
                for needle in needles:
                    self.assertIn(needle, ok.stdout, (script, lang))
            self.assertEqual(self.run_cli("en", script, "--help", "extra").returncode, 2, script)

    def test_version(self):
        out = self.run_cli("en", "herdr-resume", "--version")
        self.assertEqual(out.stdout.strip(), f"herdr-resume {hr.__version__}")


class LangTest(unittest.TestCase):
    CASES = [
        ({"LANG": "C.UTF-8"}, "en"),
        ({"LANG": "zh_CN.UTF-8"}, "zh"),
        ({"LANG": "en_US.UTF-8", "LC_ALL": "zh_TW.UTF-8"}, "zh"),
        ({"LANG": "zh_CN.UTF-8", "LC_MESSAGES": "en_US.UTF-8"}, "en"),
        ({"LANG": "C.UTF-8", "LANGUAGE": "zh_CN"}, "en"),
        ({"LANG": "en_US.UTF-8", "LANGUAGE": "zh_CN:en"}, "zh"),
        ({"LANG": "zh_CN.UTF-8", "HERDR_RESUME_LANG": "en"}, "en"),
        ({"LANG": "C.UTF-8", "HERDR_RESUME_LANG": "zh"}, "zh"),
        ({}, "en"),
    ]

    def test_detection(self):
        keys = ("LANG", "LC_ALL", "LC_MESSAGES", "LANGUAGE", "HERDR_RESUME_LANG")
        for env, want in self.CASES:
            clean = {k: v for k, v in os.environ.items() if k not in keys}
            with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
                self.assertEqual(hr.lang(), want, env)

    def test_messages_in_both_languages(self):
        self.assertEqual(set(hr.MESSAGES["en"]), set(hr.MESSAGES["zh"]))
        for lang, want in (("en", "claude session abcdef12 (w / x)"),
                           ("zh", "claude 会话 abcdef12（w / x）")):
            with mock.patch.dict(os.environ, {"HERDR_RESUME_LANG": lang}):
                desc = hr.t("desc", agent="claude", sid="abcdef12", where=hr.t("where", where="w / x"))
            self.assertEqual(desc, want)


class HelpTest(unittest.TestCase):
    def test_help(self):
        for lang, needles in CliHelpTest.SECTIONS.items():
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"HERDR_RESUME_LANG": lang}), redirect_stdout(out):
                self.assertEqual(hr.main(["--help"]), 0)
            for needle in needles:
                self.assertIn(needle, out.getvalue())


class NativeOsc7577YieldTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parent.parent
    ZSH_SCRIPT = ROOT / "herdr-resume.zsh"

    def _run_zsh_ic(self, exec_str: str, state_dir: Path, terminal: str = "t99") -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "HC_TERMINAL_ID": terminal,
            "HC_SESSION": "default",
            "HERDR_RESUME_STATE": str(state_dir),
            "ZDOTDIR": str(state_dir / "zdot"),
        }
        return subprocess.run(
            ["zsh", "-ic", exec_str, "zsh", "/bin/true", "dummy"],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )

    def test_exact_herdr_core_0123_wrappers_clear_stale_record_and_yield(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zdot = root / "zdot"
            zdot.mkdir()
            (zdot / ".zshrc").write_text(
                f'source "{self.ZSH_SCRIPT}"\n'
                '(( ${+functions[_herdr_resume_precmd]} )) && print -r -- "HOOK_LOADED" || print -r -- "HOOK_SKIPPED"\n',
                encoding="utf-8",
            )
            rec = root / "default" / "t99.json"
            rec.parent.mkdir(parents=True)

            wrappers = [
                'exec "$1" __resume "$2" --first',
                '"$1" __resume "$2"; exec "$0" -i',
                '"$1" __resume "$2"; exec "$0" -li',
            ]
            for wrapper in wrappers:
                rec.write_text('{"agent":"pi","cmd":["pi","--session","s1"]}\n', encoding="utf-8")
                # 模拟 herdr-core 0.1.23 启动包装：start_new_session + DEVNULL 无控制终端，exec "$0" -i 读到 EOF 即自然退出
                res = subprocess.run(
                    ["zsh", "-ic", wrapper, "zsh", "/bin/true", "dummy"],
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    capture_output=True,
                    text=True,
                    env={
                        **os.environ,
                        "HC_TERMINAL_ID": "t99",
                        "HC_SESSION": "default",
                        "HERDR_RESUME_STATE": str(root),
                        "ZDOTDIR": str(zdot),
                    },
                    timeout=10,
                )
                self.assertEqual(res.returncode, 0, (wrapper, res.stderr))
                self.assertFalse(rec.exists(), f"wrapper 应清理旧快照：{wrapper}")
                self.assertIn("HOOK_SKIPPED", res.stdout)

    def test_ordinary_diagnostic_mentioning_resume_does_not_delete_record(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zdot = root / "zdot"
            zdot.mkdir()
            (zdot / ".zshrc").write_text(f'source "{self.ZSH_SCRIPT}"\n', encoding="utf-8")
            rec = root / "default" / "t99.json"
            rec.parent.mkdir(parents=True)
            rec.write_text('{"agent":"pi","cmd":["pi","--session","s1"]}\n', encoding="utf-8")

            res = self._run_zsh_ic("print -r -- __resume", root)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(rec.exists(), "普通诊断命令不得误删当前终端的恢复快照")


if __name__ == "__main__":
    unittest.main()
