#!/usr/bin/env python3
"""PD 分离演示：分别给 Prefill、Decode 加压，在 Grafana 观察两侧的忙碌程度。仅依赖标准库。"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import json
import math
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


MANUAL = "The fan starts when the cabinet temperature reaches forty degrees. "
SCENARIOS = {
    "prefill": "Prefill 压力：长输入、短输出",
    "decode": "Decode 压力：短输入、长输出",
}


def positive_int(value):
    value = int(value)
    if value <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return value


def positive_float(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("必须为有限正数")
    return value


def sse_events(lines):
    """按 SSE 空行分隔事件；一个事件可以包含多行 data。"""
    data = []
    for line in lines:
        line = line.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield "\n".join(data)
                data = []
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    if data:
        yield "\n".join(data)


def read_stream(lines, started, timeout, clock=time.perf_counter):
    """消费响应并检查是否正常结束，不计算客户端性能指标。"""
    has_content = has_finish = False
    for event in sse_events(lines):
        if clock() - started > timeout:
            raise TimeoutError("请求超过超时上限")
        if event.strip() == "[DONE]":
            if not has_content or not has_finish:
                raise ValueError("流结束，但缺少有效输出或 finish_reason")
            return
        chunk = json.loads(event)
        if chunk.get("error"):
            raise ValueError("SSE 错误：" + str(chunk["error"]))
        for choice in chunk.get("choices", []):
            delta = choice.get("delta", {})
            if delta.get("content") or delta.get("reasoning_content") or delta.get("reasoning"):
                has_content = True
            if choice.get("finish_reason") is not None:
                has_finish = True
    raise ValueError("SSE 提前结束，未收到 [DONE]")


def send_request(args):
    # 每条请求更换开头，减少前缀缓存复用对 Prefill 负载的影响。
    prompt = uuid4().hex + " "
    if args.scenario == "prefill":
        prompt += MANUAL * args.long_repeats + "When does the fan start?"
        tokens = args.short_output
    else:
        prompt += "Describe how to install and maintain a cooling fan in detail."
        tokens = args.long_output
    body = {"model": args.model, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": tokens, "stream": True}
    request = Request(args.base_url + "/v1/chat/completions", json.dumps(body).encode(),
                      {"Content-Type": "application/json"})
    started = time.perf_counter()
    try:
        with urlopen(request, timeout=args.timeout) as response:
            read_stream(response, started, args.timeout)
    except HTTPError as error:
        detail = error.read(1000).decode("utf-8", errors="replace")
        error.close()
        raise RuntimeError(f"HTTP {error.code}: {detail}") from error


def run_load(args):
    deadline = time.perf_counter() + args.seconds
    stop = threading.Event()

    def worker():
        while not stop.is_set() and time.perf_counter() < deadline:
            try:
                send_request(args)
            except Exception:
                stop.set()
                raise

    print(f"并发 {args.concurrency}，持续发送 {args.seconds:g} 秒；最后一批请求会等待完成。", flush=True)
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        try:
            jobs = [pool.submit(worker) for _ in range(args.concurrency)]
            for job in as_completed(jobs):
                job.result()
        except (Exception, KeyboardInterrupt):
            print("停止发送新请求，等待已发出的请求结束。", flush=True)
            raise
        finally:
            stop.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=SCENARIOS, help="prefill：长输入短输出；decode：短输入长输出")
    parser.add_argument("--seconds", type=positive_float, default=60, help="发请求的时长，默认 60 秒")
    parser.add_argument("--concurrency", type=positive_int, default=32, help="并发数，默认 32")
    parser.add_argument("--long-repeats", type=positive_int, default=120, help="prefill 长输入中手册句子的重复次数，默认 120")
    parser.add_argument("--short-output", type=positive_int, default=8, help="prefill 的输出 token 上限，默认 8")
    parser.add_argument("--long-output", type=positive_int, default=256, help="decode 的输出 token 上限，默认 256")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Frontend 地址")
    parser.add_argument("--model", default="Qwen/Qwen3-0.6B")
    parser.add_argument("--timeout", type=positive_float, default=120, help="单次请求超时，默认 120 秒")
    parser.add_argument("--deployment", default="mocker-disagg", help="仅用于 Grafana 回放链接中的实例筛选")
    parser.add_argument("--grafana-url", default="http://127.0.0.1:3300")
    args = parser.parse_args()
    args.base_url = args.base_url.rstrip("/")
    started = time.time()
    print(f"开始：{datetime.now().astimezone().isoformat(timespec='seconds')} → {args.base_url}", flush=True)
    print(SCENARIOS[args.scenario] + "；请在 Grafana 观察 P、D 两侧。", flush=True)
    try:
        run_load(args)
    except KeyboardInterrupt:
        print("已中断。", flush=True)
        return 130
    except Exception as error:
        print(f"请求失败：{error}", flush=True)
        return 1
    finally:
        ended = time.time()
        print(f"结束：{datetime.now().astimezone().isoformat(timespec='seconds')}", flush=True)
        query = urlencode({"var-dgd": args.deployment, "from": int((started - 10) * 1000),
                           "to": int((ended + 10) * 1000)})
        print(f"Grafana 回放：{args.grafana_url.rstrip('/')}/d/dynamo-lab?{query}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
