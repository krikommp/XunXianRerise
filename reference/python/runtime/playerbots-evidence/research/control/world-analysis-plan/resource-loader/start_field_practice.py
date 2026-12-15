"""Start one fresh loopback session from a prepared combat practice kit."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid


def read_session_report(path):
    for attempt in range(21):
        try:
            return json.loads(path.read_bytes())
        except (FileNotFoundError, PermissionError):
            if attempt == 20:
                raise
            time.sleep(.05)


def publish_career_request(status, career, *, stage=0, boost=0):
    token = uuid.uuid4().hex
    tmp = status.with_name(f"switch-{token}.tmp")
    destination = status.with_name("switch.json")
    try:
        data = dict(request=token, career=career)
        if stage:
            data.update(stage=stage, boost=boost)
        tmp.write_text(json.dumps(data), encoding="utf8")
        # The Windows gateway may still have the previous request open for reading.
        for attempt in range(21):
            try:
                tmp.replace(destination)
                return token
            except PermissionError:
                if attempt == 20:
                    raise
                time.sleep(.05)
    finally:
        tmp.unlink(missing_ok=True)


def prepare_run(kit, career, line_port, seconds):
    if not 0 <= line_port <= 65535 or line_port % 4:
        raise ValueError("线路端口需为 4 的倍数，输入 0 可自动分配")
    config = json.loads((kit / "practice.json").read_bytes())
    roles = kit / "roles"
    source = roles / str(career) / "saves" / "90001.v11.bin"
    runs = kit / "runs"
    runs.mkdir(exist_ok=True)
    session = Path(tempfile.mkdtemp(dir=runs, prefix=f"career-{career}-"))
    saves = session / "saves"
    saves.mkdir()
    shutil.copyfile(source, saves / source.name)
    status = session / "live.json"
    x, _, z = config["spawn"]
    scene = config.get("scene_id", 80)
    archive = "buzhoushan.tar.gz" if scene == 133 else "field80.tar.gz"
    launch = [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(kit / "world.pyz"),
              str(kit / archive), "serve-gateway", "--from-config", "--service", "world",
              "--scene-id", str(scene), "--initialize-scene", "--port", "0", "--line-port", str(line_port),
              "--preview-world-entry", "--preview-sight-radius", "16", "--save-dir", str(saves),
              "--status-file", str(status), "--max-seconds", str(seconds), "--spawn-xz", str(x), str(z),
              "--rust-position-worker", str(kit / config["worker"]),
              "--rust-position-journal", str(session / "location.journal")]
    if scene == 133:
        launch.append("--buzhoushan-practice")
        if config.get("training"):
            launch.append("--training-dummy")
            if config.get("career_switch"):
                launch.extend(("--training-roster", str(roles)))
    return launch, status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("career", nargs="?", type=int, choices=range(1, 11))
    parser.add_argument("--line-port", type=int, default=13184, help="4 的倍数，0 为自动分配")
    parser.add_argument("--seconds", type=int, default=3600)
    args = parser.parse_args()
    if not 0 <= args.line_port <= 65535 or args.line_port % 4:
        parser.error("线路端口需为 4 的倍数，输入 0 可自动分配")
    kit = Path(__file__).resolve().parent
    profiles = json.loads((kit / "roles" / "roles.json").read_bytes())
    print("  ".join(f"{p['career']} {p['name']}" for p in profiles))
    choice = args.career
    while choice is None:
        answer = input("选择职业编号，直接回车选驭剑  ").strip() or "3"
        if answer in {str(p["career"]) for p in profiles}:
            choice = int(answer)
    launch, status = prepare_run(kit, choice, args.line_port, args.seconds)
    location = "不周山" if "--buzhoushan-practice" in launch else "狐狸坡"
    print(f"正在加载{profiles[choice - 1]['name']}和{location}地图，请等待就绪提示。\n本轮目录  {status.parent}", flush=True)
    child = subprocess.Popen(launch, cwd=kit, stdout=subprocess.DEVNULL)
    try:
        while not status.exists():
            if child.poll() is not None:
                raise RuntimeError(f"网关未启动，退出码 {child.returncode}")
            time.sleep(.2)
        report = read_session_report(status)
        print(f"已就绪  127.0.0.1  线路端口 {report['line_entry']['port']}  世界端口 {report['port']}")
        print("请用隔离测试客户端进图，选择 3 级矮胖小哨子。按 Ctrl+C 停止，再次启动会使用全新存档。", flush=True)
        return child.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)


if __name__ == "__main__":
    sys.exit(main())
