"""Windows launcher for the local Buzhoushan training session."""

import argparse
import ctypes
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from boss_practice import AUTO, BOSSES, BOOSTS, health_at, power_at
from start_field_practice import prepare_run, publish_career_request, read_session_report


KIT = Path(__file__).resolve().parent
# Ground visuals are emitted by the training gateway. Use the unmodified trigger tables.
CLIENT = KIT.parent / "client-wendao95-bzs-01a268bf" / "release" / "tty3d.exe"
PORT = 13184


def read_status(path):
    data = read_session_report(path)
    line = data["line_entry"]
    if (data["scene_id"] != 133 or not data["terrain_loaded"] or
            line["bind"] != "127.0.0.1" or line["port"] != PORT or not data.get("training")):
        raise ValueError("当前线路不是可切换职业的不周山训练局")
    return data["training"]


def powershell(script):
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference='Stop';" + script],
        capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
        env=dict(os.environ, TRAINING_CLIENT=str(CLIENT)), check=True, timeout=20,
    ).stdout.strip()


def active_status():
    owner = powershell(f"(Get-NetUDPEndpoint -LocalPort {PORT} -ErrorAction SilentlyContinue).OwningProcess")
    if not owner:
        return None
    for path in sorted((KIT / "runs").glob("career-*/live.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        if time.time() - path.stat().st_mtime > 5:
            continue
        data = read_session_report(path)
        if data.get("training", {}).get("pid") == int(owner):
            read_status(path)
            return path
    raise RuntimeError("13184 已被其他程序占用或训练线仍在启动，请稍后再试")


def close_practice_client():
    # Only the isolated executable connected to this exact local line.
    powershell(r"""
    $clients = Get-CimInstance Win32_Process -Filter "Name='tty3d.exe'" |
        Where-Object { $_.ExecutablePath -eq $env:TRAINING_CLIENT }
    foreach ($client in $clients) {
        if ($client.CommandLine -notmatch '-g\s+("127\.0\.0\.1:13184,Xunxian"|127\.0\.0\.1:13184,Xunxian)\s*$') { throw 'Different line' }
        $game = Get-Process -Id $client.ProcessId
        if ($game.Path -ne $env:TRAINING_CLIENT) { throw 'Different game' }
        [void]$game.CloseMainWindow()
        if (!$game.WaitForExit(4500)) {
            $game.Kill()
            if (!$game.WaitForExit(3000)) { throw 'Client still open' }
        }
    }
    """)


def request_career(status, career, stage=0, boost=0):
    token = publish_career_request(status, career, stage=stage, boost=boost)
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        result = read_status(status)
        if result["request"] == token:
            if (result.get("error") or result["career"] != career
                    or result.get("stage", 0) != stage or result.get("boost", 0) != boost):
                raise RuntimeError(result.get("error") or "切换失败")
            return
        time.sleep(.15)
    raise TimeoutError("训练线未确认职业，未打开客户端")


def launch(career, notify, stage=0, boost=0):
    if not CLIENT.is_file():
        raise FileNotFoundError("未找到不周山验收客户端")
    status = active_status()
    if status is None:
        notify("正在加载不周山，首次启动约需两分钟…")
        command, status = prepare_run(KIT, career, PORT, 10800)
        with status.with_name("gateway.log").open("wb") as log:
            child = subprocess.Popen(command, cwd=KIT, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        deadline = time.monotonic() + 420
        while not status.exists():
            if time.monotonic() > deadline:
                raise TimeoutError("训练线仍未就绪，请检查 gateway.log")
            if child.poll() is not None:
                raise RuntimeError(f"启动失败，请查看 {status.parent.name} 的 gateway.log")
            time.sleep(.5)
        if read_status(status)["pid"] != child.pid:
            raise RuntimeError("网关进程不匹配")
    if stage and not read_status(status).get("boss_mode"):
        raise RuntimeError("当前训练线版本不支持首领挑战，请使用新版训练包")
    notify("正在关闭本线客户端，重置角色与陪练…")
    close_practice_client()
    request_career(status, career, stage, boost)
    notify("正在打开客户端，如有系统提示请确认…")
    os.startfile(str(CLIENT), "open", f'-g "127.0.0.1:{PORT},Xunxian"', str(CLIENT.parent.parent))
    return status


def progress_text(training):
    stage = training.get("stage", 0)
    if type(stage) is not int or not 1 <= stage <= len(BOSSES):
        return ""
    data = training.get("progress") or {}
    prefix = f"第 {stage}/{len(BOSSES)} 场  {BOSSES[stage - 1][1]}"
    phase = data.get("phase")
    if phase == "cleared":
        return prefix + "  ·  本次挑战完成"
    if phase == "active":
        lines = [prefix + f"  ·  生命 {data['hp']:,} / {data['max_hp']:,}"]
        # The dropdowns may already be set up for the next run. Only use the live selection.
        tier = training.get("boost")
        if type(tier) is int and 0 <= tier < len(BOOSTS):
            label, health = BOOSTS[tier][0], health_at(tier, stage)
            lines.append(f"{label}  ·  生命 +{health // 10000} 万，力量、元神各 +{power_at(tier, stage):,}"
                         if tier else "原属性  ·  换场不补给")
        conditions = training.get("conditions")
        if conditions and conditions.get("total"):
            lines.append(f"首领选招条件已接入 {conditions['ready']}/{conditions['total']}")
            for rule in conditions.get("active_hp_rules", ()):
                missing = "、".join(f"组合 {-k}" if k < 0 else f"技能 {k}" for k in rule["missing"])
                detail = f"待接入{missing}" if missing else "本段招式已接入"
                lines.append(f"当前 {rule['low']}% < 生命 ≤ {rule['high']}%  ·  {detail}")
            if not conditions.get("active_hp_rules") and conditions.get("next_hp"):
                lines.append(f"生命降至 {conditions['next_hp']}% 时进入下一选招阶段")
        if BOSSES[stage - 1][0] == 25636:
            lines.append("喷嚏命中后每秒损失生命、法力上限的 10%。")
            lines.append("看到喷嚏起手，约 1.2 秒后按闪避。")
            lines.append("冰雨减速可驱散，自然到期后损失 80% 最大生命。")
        elif BOSSES[stage - 1][0] == 25635:
            lines.append("狼嚎命中后恐惧 8 秒，期间会随机移动。")
            lines.append("吸魂扣除法力上限的 90%。法力不足时可改用普攻。")
        return "\n".join(lines)
    if phase == "loot":
        return prefix + f"  ·  可拾取掉落，剩余 {data['seconds']} 秒"
    if phase == "cleanup":
        action = "换场" if stage < len(BOSSES) else "结束挑战"
        return prefix + f"  ·  已击败，{data['seconds']} 秒后{action}"
    if phase == "supply":
        return prefix + "  ·  已击败，等待换场补给"
    return prefix


def main():
    import tkinter as tk
    from tkinter import messagebox, ttk

    parser = argparse.ArgumentParser()
    parser.add_argument("--select", type=int, choices=range(1, 11))
    args = parser.parse_args()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    mutex = kernel.CreateMutexW(None, False, "Local\\BuzhoushanTraining13184")
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    title = "不周山 · 切换职业"
    if ctypes.get_last_error() == 183:
        user = ctypes.windll.user32
        user.FindWindowW.restype = ctypes.c_void_p
        window = ctypes.c_void_p(user.FindWindowW(None, title))
        if window:
            user.ShowWindow(window, 9)
            user.SetForegroundWindow(window)
        return
    root = tk.Tk()
    root.title(title)
    root.resizable(False, False)
    root.configure(bg="#f4f3ec", padx=20, pady=18)
    profiles = json.loads((KIT / "roles" / "roles.json").read_bytes())
    buttons = []
    events = queue.Queue()
    status = tk.StringVar(value="选择职业，自动打开验收客户端")
    def label(text="", size=10, **kwargs):
        return tk.Label(root, text=text, font=("Microsoft YaHei UI", size), anchor="w",
                        bg="#f4f3ec", fg="#213e3c", **kwargs)
    label("不周山   /   100 级战斗验收", 16).grid(row=0, column=0, columnspan=2, sticky="ew")
    label("切换将重开本线客户端，重置本局进度、技能栏和目标。").grid(
        row=1, column=0, columnspan=2, sticky="ew", pady=(4, 12))

    stage_box = ttk.Combobox(root, state="readonly", width=26, font=("Microsoft YaHei UI", 10),
                            values=["普通陪练"] + [f"第 {i:02} 场   {name}  ·  {key}"
                                                    for i, (key, name) in enumerate(BOSSES, 1)])
    stage_box.current(0)
    stage_box.grid(row=2, column=0, padx=3, sticky="ew")
    boost_box = ttk.Combobox(root, state="disabled", width=16, font=("Microsoft YaHei UI", 10),
                            values=[label if not hp or i == AUTO else f"{label}   生命 +{hp // 10000} 万"
                                    for i, (label, _, hp) in enumerate(BOOSTS)])
    boost_box.current(AUTO)
    boost_box.grid(row=2, column=1, padx=3, sticky="ew")
    hint = tk.StringVar()
    def options(event=None):
        stage = stage_box.current()
        boost_box.configure(state="readonly" if stage else "disabled")
        power = power_at(boost_box.current(), stage)
        health = health_at(boost_box.current(), stage)
        hint.set(f"起始生命 +{health // 10000} 万，力量、元神各 +{power:,}。掉落保留 30 秒。"
                 + ("换场补满生命和法力。" if boost_box.current() else "")
                 if stage else "可选首领起始场次，重打或跳关时重新选场次和职业。")
    for box in (stage_box, boost_box):
        box.bind("<<ComboboxSelected>>", options)
    options()
    label(textvariable=hint, wraplength=420).grid(row=3, column=0, columnspan=2, sticky="ew", pady=(6, 8))

    def run(profile, stage, boost):
        try:
            path = launch(profile["career"], events.put, stage, boost)
            events.put((True, profile["name"] + "已就绪，请登录进入不周山", path if stage else None))
        except Exception as exc:
            events.put((False, str(exc), None))

    def choose(profile):
        for button in buttons:
            button.configure(state="disabled")
        status.set("正在检查训练线…")
        stage = stage_box.current()
        boost = boost_box.current() if stage else 0
        stage_box.configure(state="disabled")
        boost_box.configure(state="disabled")
        threading.Thread(target=run, args=(profile, stage, boost), daemon=True).start()

    for i, profile in enumerate(profiles):
        weapon, artifact = profile["gear_names"][:2]
        button = tk.Button(root, text=f'{profile["name"][:-2]}    {weapon} · {artifact}',
                           bg="#205c57", activebackground="#31736d", fg="white", activeforeground="white",
                           font=("Microsoft YaHei UI", 11), width=20, pady=9, relief="flat", cursor="hand2",
                           command=lambda p=profile: choose(p))
        button.grid(row=4 + i // 2, column=i % 2, padx=3, pady=3)
        buttons.append(button)
    label(textvariable=status, wraplength=420).grid(row=9, column=0, columnspan=2, sticky="ew", pady=(12, 0))
    progress = tk.StringVar()
    label(textvariable=progress, wraplength=420, justify="left").grid(row=10, column=0, columnspan=2, sticky="ew")
    report_path = None

    def refresh_progress():
        # Read the selected run once. Never perform retries on the Tk thread.
        if report_path:
            try:
                if time.time() - report_path.stat().st_mtime > 5:
                    progress.set("训练线状态暂未更新")
                else:
                    training = json.loads(report_path.read_bytes())["training"]
                    progress.set(progress_text(training))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                progress.set("正在读取本局进度…")
        root.after(1000, refresh_progress)

    def poll():
        nonlocal report_path
        while not events.empty():
            event = events.get()
            if isinstance(event, str):
                status.set(event)
                continue
            ok, text, path = event
            if ok:
                report_path = path
                progress.set("")
            status.set(text if ok else "未完成切换，可重新选择职业")
            for button in buttons:
                button.configure(state="normal")
            stage_box.configure(state="readonly")
            options()
            if not ok:
                messagebox.showerror(title, text)
        root.after(150, poll)
    root.protocol("WM_DELETE_WINDOW", lambda: root.destroy() if buttons[0]["state"] == "normal" else root.bell())
    if args.select:
        choose(profiles[args.select - 1])
    poll()
    refresh_progress()
    root.mainloop()


if __name__ == "__main__":
    main()
