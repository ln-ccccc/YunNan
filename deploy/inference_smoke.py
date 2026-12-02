#!/usr/bin/env python3
"""发布门禁的最后一道：用实际运行的推理 Worker 和真实 GPU 跑一次项目推理，核对成果发布与读取（接口级，不需要浏览器）。

2026-12-02 的教训：切换后的 46 项核对全过，生产上每次项目推理却在发布成果阶段失败——容器健康、代码指纹、
版本自述都说明不了"推理能跑通"。这一步有副作用（会给目标矿山这一年重新发布一版自动成果），所以由人挑好目标来做：

    python deploy/inference_smoke.py --project 10 --image <影像.tif> --year 2023 --expect-fid 696
        [--backend http://127.0.0.1:5008] [--env-file .env] [--expect-sha <短提交号>] [--allow-cpu]
        [--timeout 900] [--release <发布目录>]

登录账号从环境文件读 ADMIN_USERNAME / ADMIN_PASSWORD（缺省 .env），全程不打印。
走的是业务人员"从项目进入地物分类"的同一条路：分片上传（/api/file/upload/*）→ 创建任务
（/api/analysis/kml_roi_inference，带 project_id）→ 等终态 → 核对任务结果、成果文件接口与成果清单。
--expect-fid 是这幅影像应当命中的矿山；命中的其它矿山同样会被重新发布，跑之前先备份它们现有的成果。
给了 --release 就把结果记进发布根目录的切换状态文件（.switch-state.json 的 smoke 一项）。
界面上的读取（矿山详情、解译平台历史）仍要用浏览器打开看一眼，这一步代替不了。
"""
import argparse
import hashlib
import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_tool  # noqa: E402

CHUNK_BYTES = 64 * 1024 * 1024          # 与解译平台的前端一致（frontend/src/utils/uploadChunking.mjs）
SEGMENTATION_TYPE = 4                   # 解译平台「地物分类」上传时传的 type（Segmentation.vue）
TERMINAL = {"succeeded", "succeeded_with_fallback", "partial_failed", "failed", "cancelled"}


class Client:
    def __init__(self, backend):
        self.backend = backend.rstrip("/")
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def call(self, method, path, body=None, headers=None, timeout=120):
        """返回 (状态码, 解析后的 JSON 或 None, 原始正文)。连不上时状态码为 None。"""
        request = urllib.request.Request(self.backend + path, method=method, data=body)
        request.add_header("Connection", "close")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as error:
            raw = error.read()
            status = error.code
        except (urllib.error.URLError, OSError) as error:
            return None, None, str(error).encode("utf-8")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except ValueError:
            parsed = None
        return status, parsed, raw

    def json(self, method, path, payload=None, timeout=120):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = None if payload is None else {"Content-Type": "application/json"}
        return self.call(method, path, body, headers, timeout)


def say(ok, title, detail=""):
    print("[%s] %s%s" % ("通过" if ok else "失败", title, (" —— " + detail) if detail else ""))
    return bool(ok)


def credentials(env_file):
    values = release_tool.env_values(env_file, ["ADMIN_USERNAME", "ADMIN_PASSWORD"])
    if not values["ADMIN_USERNAME"] or not values["ADMIN_PASSWORD"]:
        sys.exit("环境文件里没有 ADMIN_USERNAME / ADMIN_PASSWORD：%s" % env_file)
    return values["ADMIN_USERNAME"], values["ADMIN_PASSWORD"]


def upload(client, image):
    """与解译平台相同的分片上传协议，返回服务器上的原始 TIFF 路径。"""
    data = image.read_bytes()
    upload_key = hashlib.sha256(
        ("%s:%d:%d" % (image.name, len(data), int(image.stat().st_mtime * 1000))).encode("utf-8")).hexdigest()
    status, body, _ = client.json("POST", "/api/file/upload/init", {
        "upload_key": upload_key, "filename": image.name, "total_size": len(data), "mime": "image/tiff", "chunk_size": CHUNK_BYTES})
    state = (body or {}).get("data") if status == 200 else None
    if not state or not state.get("session_id"):
        raise RuntimeError("分片上传初始化失败：HTTP %s %s" % (status, (body or {}).get("msg")))
    received = set(state.get("received") or [])
    index, start = 0, 0
    while start < len(data):
        chunk = data[start:start + CHUNK_BYTES]
        if index not in received:
            status, body, _ = client.call("POST", "/api/file/upload/chunk/%s/%d" % (urllib.parse.quote(state["session_id"]), index),
                                          chunk, {"Content-Type": "application/octet-stream",
                                                  "X-Chunk-Sha256": hashlib.sha256(chunk).hexdigest()}, timeout=600)
            if status != 200:
                raise RuntimeError("第 %d 块上传失败：HTTP %s %s" % (index, status, (body or {}).get("msg")))
        index, start = index + 1, start + CHUNK_BYTES
    if not state.get("done"):
        status, body, _ = client.json("POST", "/api/file/upload/complete/" + urllib.parse.quote(state["session_id"]),
                                      {"type": SEGMENTATION_TYPE, "isSlice": True, "keepRawTiff": True, "mime": "image/tiff"}, timeout=1800)
    results = (body or {}).get("data") if status == 200 else None
    if state.get("done") and isinstance(state.get("result"), list) and not results:
        results = state["result"]
    if not isinstance(results, list) or not results or not results[0].get("raw_tiff_path"):
        raise RuntimeError("上传完成但没有拿到 TIFF 路径：HTTP %s %s" % (status, (body or {}).get("msg")))
    return results[0]["raw_tiff_path"]


def main(argv):
    parser = argparse.ArgumentParser(description="真实 GPU 推理冒烟（发布门禁最后一道）")
    parser.add_argument("--project", type=int, required=True, help="项目编号")
    parser.add_argument("--image", required=True, help="要上传的影像（GeoTIFF）")
    parser.add_argument("--year", required=True, help="影像年份，例如 2023")
    parser.add_argument("--expect-fid", type=int, required=True, help="这幅影像应当命中的矿山编号")
    parser.add_argument("--backend", default="http://127.0.0.1:5008")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--expect-sha", help="后端版本自述应当等于的短提交号")
    parser.add_argument("--allow-cpu", action="store_true", help="接受 CPU 回退（默认必须是 cuda:0）")
    parser.add_argument("--timeout", type=int, default=900, help="等任务到终态的上限（秒）")
    parser.add_argument("--release", help="发布目录；给了就把结果记进切换状态文件")
    args = parser.parse_args(argv[1:])
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", newline="\n")
    image = Path(args.image)
    if not image.is_file():
        sys.exit("找不到影像：%s" % image)
    client = Client(args.backend)
    username, password = credentials(args.env_file)
    rows = []

    status, body, _ = client.json("POST", "/api/auth/login", {"username": username, "password": password})
    if status != 200:
        sys.exit("后端登录失败：HTTP %s（账号取自 %s）" % (status, args.env_file))
    if args.expect_sha:
        reported = ((client.json("GET", "/api/system/version")[1] or {}).get("data") or {}).get("git_sha")
        rows.append(say(reported == args.expect_sha, "后端版本自述", "git_sha=%s，应当是 %s" % (reported, args.expect_sha)))
    capability = ((client.json("GET", "/api/inference/capabilities")[1] or {}).get("data") or {})
    heartbeat = capability.get("updated_at")
    age = "未知"
    if heartbeat:
        try:
            moment = datetime.strptime(str(heartbeat)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            age = str(int((datetime.now(timezone.utc) - moment).total_seconds()))
        except ValueError:
            pass
    rows.append(say(capability.get("worker_status") == "ready" and bool(capability.get("effective_device")), "推理 Worker 能力心跳",
                    "设备 %s，%s 秒前更新 %s" % (capability.get("effective_device"), age, "、".join(capability.get("warnings") or []))))

    try:
        tif_path = upload(client, image)
    except RuntimeError as error:
        rows.append(say(False, "分片上传", str(error)))
        return finish(rows, args, None)
    rows.append(say(True, "分片上传", "%s（%d 字节）" % (image.name, image.stat().st_size)))

    status, body, _ = client.json("POST", "/api/analysis/kml_roi_inference", {
        "old_tif_path": tif_path, "new_tif_path": tif_path, "year": args.year, "device": "auto", "project_id": args.project})
    routed = (body or {}).get("data") or {}
    matched = [str(item) for item in routed.get("matched_fids") or []]
    job = routed.get("job") or {}
    rows.append(say(status == 201 and routed.get("mode") == "project" and str(args.expect_fid) in matched and bool(job.get("id")),
                    "创建推理任务", "HTTP %s，mode=%s，命中矿山 %s %s" % (status, routed.get("mode"), matched, "、".join(routed.get("warnings") or []))))
    if not job.get("id") or routed.get("mode") != "project":
        return finish(rows, args, None)

    started, current = time.time(), {"status": "queued"}
    while time.time() - started < args.timeout and current.get("status") not in TERMINAL:
        time.sleep(2)
        current = ((client.json("GET", "/api/inference/jobs/" + urllib.parse.quote(job["id"]))[1] or {}).get("data")) or current
    elapsed = round(time.time() - started)
    device = current.get("effective_device")
    on_gpu = device == "cuda:0"
    rows.append(say(current.get("status") == "succeeded" and (on_gpu or args.allow_cpu), "任务终态",
                    "%s，设备 %s，用时 %d 秒 %s" % (current.get("status"), device, elapsed, json.dumps(current.get("error") or {}, ensure_ascii=False)[:300])))
    result = current.get("result") or {}
    display = result.get("display_results") or []
    fid, year = str(args.expect_fid), str(args.year)
    rows.append(say(any(str(item.get("fid")) == fid and str(item.get("year")) == year and item.get("vector_status") == "ready" for item in display),
                    "成果发布", "写入 %s，缺失 %s，失败切片 %s" % (result.get("written_fid_list"), result.get("missing_fid_list"), result.get("failed_tiles"))))
    base = "/api/projects/%d/outputs/inference/%d/%s+%s" % (args.project, args.expect_fid, fid, year)
    files = []
    for suffix in (".png", "_src.png", "_label.tif"):
        status, _, raw = client.call("GET", base + suffix)
        files.append((suffix, status, len(raw)))
    rows.append(say(all(item[1] == 200 and item[2] > 0 for item in files), "成果文件接口", "、".join("%s %s %d 字节" % item for item in files)))
    listing = ((client.json("GET", "/api/projects/%d/classification-results" % args.project)[1] or {}).get("data")) or []
    items = listing if isinstance(listing, list) else (listing.get("items") or listing.get("results") or [])
    ready = any(str(item.get("mine_fid")) == fid and str(item.get("year")) == year and item.get("vector_status") == "ready" for item in items)
    rows.append(say(ready, "成果清单", "矿山 %s 的 %s 年成果 %s" % (fid, year, "已就绪" if ready else "不在清单里或未就绪")))
    return finish(rows, args, {"job_id": job["id"], "status": current.get("status"), "device": device, "elapsed_seconds": elapsed,
                               "matched_fids": matched, "stage_durations": result.get("stage_durations")})


def finish(rows, args, smoke):
    failed = rows.count(False)
    print("\n冒烟 %d 项，%d 项不符。" % (len(rows), failed))
    if args.release:
        release = Path(args.release).resolve()
        record = {"status": "passed" if not failed and smoke else "failed", "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "project_id": args.project, "expect_fid": args.expect_fid, "year": args.year, "image": Path(args.image).name, **(smoke or {})}
        import argparse as _argparse
        release_tool.cmd_state(_argparse.Namespace(action="update", path=str(release.parent / ".switch-state.json"),
                                                   patch=json.dumps({"smoke": record}, ensure_ascii=False)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
