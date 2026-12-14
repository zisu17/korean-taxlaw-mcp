"""국세청·OLTA 공개 응답을 한 번 기록하고 같은 질문을 오프라인에서 재생한다.

개발용 tiktoken 필요. --record 외에는 실제 원천에 요청하지 않는다.
원천 응답 디렉터리는 저장소 밖에 두고 공개하지 않는다.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import tiktoken
from fastmcp import Client

from korean_taxlaw_mcp import action_client, olta_client
from korean_taxlaw_mcp.cache import cache
from korean_taxlaw_mcp.domains import maintenance
from korean_taxlaw_mcp.server import mcp

ENC = tiktoken.get_encoding("o200k_base")


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def tokens(value):
    return len(ENC.encode_ordinary(value if isinstance(value, str) else dump(value)))


def fingerprint(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


class Replay:
    def __init__(self, folder: Path, record: bool):
        self.folder = folder
        self.record = record
        self.calls = 0
        self.missing = []

    def wrap(self, func):
        async def request(*args, **kwargs):
            self.calls += 1
            key = fingerprint([func.__name__, args, kwargs])
            path = self.folder / (key + ".json")
            if not path.exists():
                if not self.record:
                    self.missing.append(key)
                    raise ValueError(f"기록에 없는 요청 {key}")
                result = await func(*args, **kwargs)
                path.write_text(dump(result), encoding="utf-8")
                return result
            return json.loads(path.read_text(encoding="utf-8"))
        return request


async def scenarios(client, replay, optimized):
    rows = []

    async def run(question, workflow):
        cache.clear()
        maintenance.reset()
        replay.calls = 0
        steps = []

        async def call(name, **arguments):
            start = perf_counter()
            result = await client.call_tool(name, arguments)
            elapsed = perf_counter() - start
            text = result.content[0].text
            label, raw = text.split("\n", 1)
            data = json.loads(raw)
            if label != "[OK]":
                raise ValueError((name, label, data["error"]["message"]))
            steps.append({"tool": name, "request": tokens({"name": name, "arguments": arguments}),
                          "response": tokens(text), "elapsedMs": round(elapsed * 1000, 2)})
            return data

        evidence = await workflow(call, question)
        if replay.missing:
            raise ValueError(replay.missing)
        rows.append({"question": question, "questionTokens": tokens(question), "steps": steps,
                     "sourceCalls": replay.calls, "evidence": fingerprint(evidence)})
        if replay.record:
            await asyncio.sleep(1)

    def doc_key(doc):
        return [doc["ntstDcmId"], doc["documentNumber"], doc["registrationDate"], doc["title"]]

    async def ruling(call, _question):
        result = await call("lookup_tax_document", document_number="서면-2026-법규재산-0119",
                            **({"sections": ["facts"]} if optimized else {}))
        doc = result["document"]
        assert doc["documentNumber"] == "서면-2026-법규재산-0119"
        return [doc_key(doc), doc["facts"], doc["answer"], doc["sourceUrl"], doc["maintenance"]["status"]]

    async def decisions(call, _question):
        result = await call("search_tax_decisions", query="명의신탁", type="tribunal", sort="latest", limit=5,
                            **({"brief": True} if optimized else {}))
        assert len(result["items"]) == 5
        return [result["total"], [doc_key(i) for i in result["items"]]]

    async def guidance(call, _question):
        args = {"kind": "basic_ruling", "law_name": "법인세법"}
        result = await call("search_tax_guidance", **args, limit=20,
                            **({"brief": True} if optimized else {}))
        items = result["items"]
        selected = next(i for i in items if i.get("number") == "2-0-3")
        if "text" not in selected:
            selected = (await call("get_tax_guidance", **args, revision_year=result["revisionYear"],
                                   item_id=selected["itemId"]))["item"]
        return [result["revisionYear"], [[i["itemId"], i["title"]] for i in items], selected["text"]]

    async def research(call, question):
        data = await call("tax_research", question=question, keywords=["명의신탁", "주식", "증여세"],
                          include_guidance=False, relax=False, limit_per_layer=3,
                          **({"sources": ["interpretation", "decision"]} if optimized else {}))
        layers = [layer for layer in data["layers"] if layer["layer"] in
                  ("국세청 해석례", "불복 결정례(적부·이의·심사·심판)")]
        assert len(layers) == 2 and all(layer["status"] == "found" for layer in layers)
        first = layers[0]["items"][0]
        doc = (await call("get_tax_document", ntst_dcm_id=first["ntstDcmId"], detail="compact"))["document"]
        assert first["ntstDcmId"] == doc["ntstDcmId"] and doc["answer"]
        return [[[doc_key(i), i.get("summary")] for layer in layers for i in layer["items"]],
                doc_key(doc), doc.get("answer"), doc["sourceUrl"], doc["maintenance"]["status"]]

    async def citations(call, question):
        result = await call("verify_tax_citations", text=question, **({"brief": True} if optimized else {}))
        expected = ([("confirmed", "match", "not_applicable")] * 3 if question.startswith("지방세") else [
            ("confirmed", "match", "deleted"), ("confirmed", "match", "maintained"),
            ("confirmed", "mismatch", "maintained"), ("unverified", None, None),
        ])
        checks = [(i["existence"], i.get("dateCheck"), i.get("maintenance", {}).get("status"))
                  for i in result["items"]]
        if checks != expected:
            raise ValueError(f"인용 검증 결과를 확인하세요. {checks}")
        return [[i["cited"], i["existence"], i.get("dateCheck"), i.get("citedDate"),
                 i.get("document", {}).get("documentNumber"), i.get("document", {}).get("registrationDate"),
                 i.get("document", {}).get("sourceUrl"), i.get("maintenance"), i.get("contentCheck")]
                for i in result["items"]]

    await run("서면-2026-법규재산-0119의 사실관계와 회신, 정비 상태를 확인해 줘.", ruling)
    await run("명의신탁 관련 최신 심판례 5건의 번호, 결정일과 제목을 알려 줘.", decisions)
    await run("법인세법 기본통칙 첫 20개 목차 항목과 2-0-3의 원문을 보여 줘.", guidance)
    q = "주식 명의신탁 증여세 관련 국세청 해석례와 불복 결정례를 3건씩 찾고 첫 해석례의 회신과 정비 상태를 확인해 줘."
    await run(q, research)
    q = "지방세 인용 번호와 날짜를 대조해 줘. 조심2026지0370(2026.11.19.), 법제처26-0394(2026.9.8.), 부동산세제과 1794(2026.6.9.)"
    await run(q, citations)
    q = "서면-2021-법령해석법인-1922(2021.6.16.), 기획재정부 조세정책과-1837(2023.9.5.), 기획재정부 조세정책과-1837(2022.9.5.), 조심-2025-서-021559의 실재·일자·삭제 여부를 대조해 줘."
    await run(q, citations)
    return rows


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--optimized", action="store_true")
    parser.add_argument("--baseline", type=Path, help="비교할 개선 전 결과 JSON. 핵심 근거가 달라지면 실패")
    args = parser.parse_args()
    if args.record:
        args.folder.mkdir(parents=True, exist_ok=True)
    replay = Replay(args.folder, args.record)
    with patch.object(action_client, "_post_action", replay.wrap(action_client._post_action)), \
            patch.object(olta_client, "_request", replay.wrap(olta_client._request)):
        async with Client(mcp) as client:
            tools = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in await client.list_tools()]
            sizes = {t["name"]: [tokens(t["description"]), tokens(t["inputSchema"]), tokens(t)] for t in tools}
            rows = await scenarios(client, replay, args.optimized)
    if args.baseline:
        reference = json.loads(args.baseline.read_text(encoding="utf-8"))
        if reference["encoding"] != ENC.name:
            raise ValueError("기준 결과와 토크나이저가 다릅니다.")
        for left, right in zip(reference["workflows"], rows, strict=True):
            if left["question"] != right["question"] or left["evidence"] != right["evidence"]:
                raise ValueError(f"질문 또는 근거가 다릅니다. {right['question']}")
    steps = [step for row in rows for step in row["steps"]]
    totals = {"question": sum(row["questionTokens"] for row in rows),
              "request": sum(s["request"] for s in steps), "response": sum(s["response"] for s in steps),
              "toolCalls": len(steps), "sourceCalls": sum(row["sourceCalls"] for row in rows)}
    print(dump({"encoding": ENC.name, "record": args.record, "optimized": args.optimized, "tools": sizes, "catalog": tokens({"tools": tools}),
                "instructions": tokens(mcp.instructions), "totals": totals, "workflows": rows}))


if __name__ == "__main__":
    asyncio.run(main())
