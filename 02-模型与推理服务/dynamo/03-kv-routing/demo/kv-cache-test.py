#!/usr/bin/env python3
"""KV 路由演示：同一前缀反复提问，在 Grafana 观察请求落点与预计命中率。仅依赖标准库。"""
import argparse
import json
import time
from datetime import datetime
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

MANUAL = "The fan starts when the cabinet temperature reaches forty degrees. " * 60
QUESTIONS = ("When does the fan start?", "How hot must the cabinet get before the fan starts?")


def ask(base_url, prompt, tokens=8):
    body = {"model": "Qwen/Qwen3-0.6B", "max_tokens": tokens, "stream": True,
            "messages": [{"role": "user", "content": prompt}]}
    request = Request(base_url + "/v1/chat/completions", data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=120) as response:
        for line in response:
            if line.startswith(b"data:"):
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    return
                chunk = json.loads(payload)
                if "error" in chunk:
                    raise RuntimeError(chunk["error"])
    raise RuntimeError("流式响应提前结束")


def probe_cache(base_url, rounds, interval, fresh_prefix):
    prefix = uuid4().hex + " " + MANUAL
    mode = "每个请求使用新前缀" if fresh_prefix else "本轮所有问题共享同一前缀"
    print(f"缓存实验：{mode}；共 {rounds * 2} 个请求，间隔 {interval:g} 秒。", flush=True)
    for i in range(rounds * 2):
        question = QUESTIONS[i % len(QUESTIONS)]
        if fresh_prefix:
            prefix = uuid4().hex + " " + MANUAL
        ask(base_url, prefix + question)
        print(f"[{i + 1:02d}/{rounds * 2}] {question}", flush=True)
        if i + 1 < rounds * 2:
            time.sleep(interval)


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return number


def positive_float(value):
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("必须为有限正数")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=positive_int, default=12, help="轮数，每轮两个问题，默认 12")
    parser.add_argument("--interval", type=positive_float, default=2, help="请求间隔，单位秒，默认 2")
    parser.add_argument("--fresh-prefix", action="store_true", help="每个请求换前缀，用作不复用缓存的对照")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="端口转发后的 Frontend 地址")
    parser.add_argument("--deployment", help="Grafana 中的实例名，例如 mocker-kv；提供后输出回放链接")
    parser.add_argument("--grafana-url", default="http://127.0.0.1:3300", help="Grafana 地址")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")
    started = time.time()
    print(f"开始：{datetime.now().astimezone().isoformat(timespec='seconds')} → {base_url}", flush=True)
    probe_cache(base_url, args.rounds, args.interval, args.fresh_prefix)
    ended = time.time()
    print(f"结束：{datetime.now().astimezone().isoformat(timespec='seconds')}", flush=True)
    if args.deployment:
        query = urlencode({"var-dgd": args.deployment, "from": int((started - 10) * 1000),
                           "to": int((ended + 10) * 1000)})
        print(f"Grafana 回放：{args.grafana_url.rstrip('/')}/d/dynamo-lab?{query}", flush=True)
        print("等待约 10 秒，让最后几次采集落盘，再打开回放。", flush=True)


if __name__ == "__main__":
    main()
