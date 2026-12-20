"""Deterministic workloads and exact ground-truth oracle for T11 hidden tests."""

from __future__ import annotations

from collections import defaultdict
from bisect import bisect_left
import math
import random
from typing import Any

from runtime import SpanLedger

BUCKET_MS = 60_000
BASE_MS = 1_700_000_000_000 - (1_700_000_000_000 % BUCKET_MS)


def _span_rec(
    span_id: str,
    trace_id: str,
    parent_id: str | None,
    service: str,
    tenant: str,
    start_ms: int,
    duration_ms: float,
    status: str = "ok",
    operation: str = "op",
    tags: dict[str, str] | None = None,
) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "span_id": span_id,
        "trace_id": trace_id,
        "parent_id": parent_id,
        "service": service,
        "operation": operation,
        "tenant": tenant,
        "start_ms": start_ms,
        "duration_ms": duration_ms,
        "status": status,
    }
    if tags:
        rec["tags"] = dict(tags)
    return rec


def make_core_ledger() -> SpanLedger:
    """Small hand-crafted ledger covering Tier 0 edge cases."""
    ledger = SpanLedger(BUCKET_MS)
    b = BASE_MS
    recs = [
        # tr_a: multi-span with overlapping children and tags on root only
        _span_rec("a_root", "tr_a", None, "gateway", "acme", b + 1_000, 100.0, "ok", "GET /a", {"env": "prod", "tier": "vip"}),
        _span_rec("a_c1", "tr_a", "a_root", "orders", "acme", b + 1_010, 60.0, "error", "fetch", {"env": "prod", "child_only": "yes"}),
        _span_rec("a_c2", "tr_a", "a_root", "cache", "acme", b + 1_020, 130.0, "ok", "get", {"env": "staging"}),
        # tr_b: spans across boundary [b+60_000, b+120_000)
        _span_rec("b_root", "tr_b", None, "gateway", "acme", b + 59_500, 50.0, "ok", "POST /b", {"env": "prod", "tier": "std"}),
        _span_rec("b_c1", "tr_b", "b_root", "payments", "acme", b + 60_500, 40.0, "error", "charge", {"env": "prod", "tier": "vip"}),
        # tr_c: exact tie in critical_path duration (path1: c_r -> c_b = 100, path2: c_r -> c_a = 100)
        _span_rec("c_r", "tr_c", None, "gateway", "acme", b + 2_000, 50.0, "ok"),
        _span_rec("c_b", "tr_c", "c_r", "orders", "acme", b + 2_005, 50.0, "ok"),
        _span_rec("c_a", "tr_c", "c_r", "auth", "acme", b + 2_006, 50.0, "ok"),
        # tr_cyc: malformed cycle
        _span_rec("cyc_1", "tr_cyc", "cyc_2", "orders", "acme", b + 3_000, 30.0, "ok"),
        _span_rec("cyc_2", "tr_cyc", "cyc_1", "cache", "acme", b + 3_005, 45.0, "ok"),
        # tr_other: different tenant at same time, plus cross-tenant parent attempt
        _span_rec("o_root", "tr_other", None, "gateway", "beta", b + 1_000, 999.0, "error", "GET /o", {"env": "prod", "tier": "vip"}),
        _span_rec("x_child", "tr_x", "o_root", "orders", "acme", b + 1_500, 25.0, "ok"),
        # Histogram values with ties
        _span_rec("h1", "tr_h1", None, "search", "acme", b + 61_000, 10.0, "ok", tags={"region": "us-east", "k": "b"}),
        _span_rec("h2", "tr_h2", None, "search", "acme", b + 62_000, 20.0, "ok", tags={"region": "eu-west", "k": "a"}),
        _span_rec("h3", "tr_h3", None, "search", "acme", b + 63_000, 30.0, "ok", tags={"region": "ap-south", "k": "a"}),
        _span_rec("h4", "tr_h4", None, "search", "acme", b + 64_000, 40.0, "ok", tags={"region": "us-east", "k": "b"}),
        _span_rec("h5", "tr_h5", None, "search", "acme", b + 65_000, 50.0, "ok"),
        # Exactly at end boundary b + 120_000 (excluded from [b, b+120_000))
        _span_rec("edge_end", "tr_edge", None, "gateway", "acme", b + 120_000, 777.0, "ok", tags={"env": "canary"}),
    ]
    ledger.ingest(recs)
    return ledger


def make_fleet_ledger(
    num_buckets: int = 240,
    spans_per_bucket: int = 12,
    seed: int = 20261220,
) -> tuple[SpanLedger, dict[str, Any]]:
    """Large multi-tenant, multi-service deterministic ledger for Tiers 1-2."""
    rng = random.Random(seed)
    ledger = SpanLedger(BUCKET_MS)
    tenants = ("acme", "beta", "gamma")
    common_services = ("gateway", "auth", "orders", "cache", "search")
    rare_service = "billing"
    rare_buckets = sorted(set(rng.sample(range(num_buckets), min(8, num_buckets))))
    rare_bucket_set = set(rare_buckets)
    envs = ("prod", "staging", "dev")
    regions = ("us-east", "us-west", "eu-west", "ap-south")

    recs: list[dict[str, Any]] = []
    span_counter = 0
    trace_counter = 0
    special_trace_id = "tr_special_cp"
    special_b1 = 15
    special_b2 = 160

    for bid in range(num_buckets):
        b_start = BASE_MS + bid * BUCKET_MS
        for j in range(spans_per_bucket):
            span_counter += 1
            trace_counter += 1
            sid = f"sp_{bid:04d}_{j:02d}"
            tid = f"tr_{bid:04d}_{j:02d}"
            tenant = tenants[(bid + j) % len(tenants)]
            if bid in rare_bucket_set and j == 0:
                tenant = "acme"
                service = rare_service
            else:
                service = common_services[rng.randrange(len(common_services))]
            offset = rng.randint(500, BUCKET_MS - 500)
            dur = round(rng.uniform(5.0, 220.0), 2)
            status = "error" if rng.random() < 0.08 else "ok"
            has_tags = (j % 3 == 0)
            tags = None
            if has_tags:
                tags = {
                    "env": envs[rng.randrange(len(envs))],
                    "region": regions[rng.randrange(len(regions))],
                    "tier": "vip" if (j % 6 == 0) else "std",
                }
            recs.append(
                _span_rec(
                    sid,
                    tid,
                    None,
                    service,
                    tenant,
                    b_start + offset,
                    dur,
                    status,
                    tags=tags,
                )
            )
            # Every 4th span gets a child in the same bucket (keeps trace tree realistic)
            if j % 4 == 0:
                csid = f"sp_{bid:04d}_{j:02d}_c"
                cservice = common_services[(rng.randrange(len(common_services)))]
                cdur = round(rng.uniform(2.0, 90.0), 2)
                cstatus = "error" if rng.random() < 0.12 else "ok"
                recs.append(
                    _span_rec(
                        csid,
                        tid,
                        sid,
                        cservice,
                        tenant,
                        b_start + offset + 5,
                        cdur,
                        cstatus,
                        tags={"env": "prod"} if (j == 0) else None,
                    )
                )

    # Inject a known cross-bucket trace for critical_path tests
    recs.append(_span_rec("scp_1", special_trace_id, None, "gateway", "acme", BASE_MS + special_b1 * BUCKET_MS + 1_000, 120.0, "ok"))
    recs.append(_span_rec("scp_2", special_trace_id, "scp_1", "orders", "acme", BASE_MS + special_b1 * BUCKET_MS + 1_020, 80.0, "ok"))
    recs.append(_span_rec("scp_3", special_trace_id, "scp_2", "payments", "acme", BASE_MS + special_b2 * BUCKET_MS + 2_000, 200.0, "error"))
    recs.append(_span_rec("scp_4", special_trace_id, "scp_1", "cache", "acme", BASE_MS + special_b2 * BUCKET_MS + 2_010, 30.0, "ok"))

    # Inject slow VIP/non-VIP traces in window [b10, b25) for top_k early-exit test
    w_start = BASE_MS + 10 * BUCKET_MS
    recs.append(_span_rec("slow_vip_1", "tr_slow_vip_1", None, "gateway", "acme", w_start + 1_000, 980.0, "ok", tags={"tier": "vip", "env": "prod"}))
    recs.append(_span_rec("slow_std_1", "tr_slow_std_1", None, "gateway", "acme", w_start + 2_000, 960.0, "ok", tags={"tier": "std", "env": "prod"}))
    recs.append(_span_rec("slow_vip_2", "tr_slow_vip_2", None, "gateway", "acme", w_start + 3_000, 940.0, "ok", tags={"tier": "vip", "env": "staging"}))
    recs.append(_span_rec("slow_nopay", "tr_slow_nopay", None, "gateway", "acme", w_start + 4_000, 920.0, "ok"))
    recs.append(_span_rec("slow_vip_3", "tr_slow_vip_3", None, "gateway", "acme", w_start + 5_000, 900.0, "ok", tags={"tier": "vip", "env": "prod"}))

    # Inject 2 cross-bucket parents for service_dependency_graph cold window [b50, b55)
    recs.append(_span_rec("xb_p1", "tr_xb1", None, "gateway", "acme", BASE_MS + 2 * BUCKET_MS + 100, 50.0, "ok"))
    recs.append(_span_rec("xb_p2", "tr_xb2", None, "auth", "acme", BASE_MS + 3 * BUCKET_MS + 200, 60.0, "ok"))
    recs.append(_span_rec("xb_c1", "tr_xb1", "xb_p1", "orders", "acme", BASE_MS + 50 * BUCKET_MS + 300, 75.0, "ok"))
    recs.append(_span_rec("xb_c2", "tr_xb2", "xb_p2", "payments", "acme", BASE_MS + 52 * BUCKET_MS + 400, 95.0, "error"))

    ledger.ingest(recs)
    meta = {
        "base_ms": BASE_MS,
        "num_buckets": num_buckets,
        "rare_service": rare_service,
        "rare_buckets": rare_buckets,
        "special_trace_id": special_trace_id,
        "special_b1": special_b1,
        "special_b2": special_b2,
        "slow_window": (w_start, BASE_MS + 25 * BUCKET_MS),
        "dep_window": (BASE_MS + 50 * BUCKET_MS, BASE_MS + 55 * BUCKET_MS),
    }
    return ledger, meta


def make_stress_ledger(
    num_buckets: int = 720,
    spans_per_bucket: int = 6,
    seed: int = 998877,
) -> tuple[SpanLedger, list[dict[str, Any]], int]:
    """12-hour mixed ledger + raw record list for exact oracle verification."""
    rng = random.Random(seed)
    ledger = SpanLedger(BUCKET_MS)
    tenants = ("acme", "beta")
    services = ("gateway", "auth", "orders", "payments", "cache", "search")
    envs = ("prod", "staging", "canary")
    tiers = ("vip", "std")

    recs: list[dict[str, Any]] = []
    for bid in range(num_buckets):
        b_start = BASE_MS + bid * BUCKET_MS
        for j in range(spans_per_bucket):
            sid = f"st_{bid:04d}_{j:02d}"
            tid = f"stt_{bid:04d}_{j // 2}"
            parent_id = f"st_{bid:04d}_{j - 1:02d}" if (j % 2 == 1) else None
            tenant = tenants[(bid + j) % 2]
            service = services[rng.randrange(len(services))]
            offset = rng.randint(100, BUCKET_MS - 100)
            dur = round(rng.uniform(3.0, 180.0), 2)
            status = "error" if rng.random() < 0.1 else "ok"
            tags = None
            if j % 2 == 0:
                tags = {"env": envs[rng.randrange(len(envs))], "tier": tiers[rng.randrange(len(tiers))]}
            recs.append(_span_rec(sid, tid, parent_id, service, tenant, b_start + offset, dur, status, tags=tags))

    ledger.ingest(recs)
    return ledger, recs, BASE_MS


class GroundTruthOracle:
    """Pure in-memory oracle over raw records (zero interaction with ledger)."""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.watermark_ms = 0
        self.spans: dict[str, dict[str, Any]] = {}
        self.ingest(records)

    def ingest(self, records: list[dict[str, Any]]) -> int:
        added = 0
        for r in records:
            sid = str(r["span_id"])
            if sid in self.spans:
                continue
            start_ms = int(r["start_ms"])
            if start_ms < self.watermark_ms:
                continue
            self.spans[sid] = {
                "span_id": sid,
                "trace_id": str(r["trace_id"]),
                "parent_id": None if r.get("parent_id") is None else str(r["parent_id"]),
                "service": str(r["service"]),
                "tenant": str(r["tenant"]),
                "start_ms": start_ms,
                "duration_ms": float(r["duration_ms"]),
                "status": str(r.get("status", "ok")),
                "tags": {str(k): str(v) for k, v in dict(r.get("tags") or {}).items()},
            }
            added += 1
        return added

    def expire_before(self, cutoff_ms: int) -> int:
        if cutoff_ms <= self.watermark_ms:
            return 0
        self.watermark_ms = cutoff_ms
        drop = [sid for sid, s in self.spans.items() if s["start_ms"] < cutoff_ms]
        for sid in drop:
            del self.spans[sid]
        return len(drop)

    @staticmethod
    def _pct(vals: list[float], p: float) -> float:
        if not vals:
            return 0.0
        idx = max(0, min(len(vals) - 1, math.ceil(p * len(vals)) - 1))
        return float(vals[idx])

    def window_stats(self, tenant: str, start_ms: int, end_ms: int, service: str | None = None) -> dict[str, Any]:
        ms = [
            s for s in self.spans.values()
            if s["tenant"] == tenant and start_ms <= s["start_ms"] < end_ms and (service is None or s["service"] == service)
        ]
        if not ms:
            return {"count": 0, "error_count": 0, "error_rate": 0.0, "total_ms": 0.0, "avg_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0}
        durs = sorted(s["duration_ms"] for s in ms)
        errs = sum(1 for s in ms if s["status"] == "error")
        tot = sum(durs)
        n = len(durs)
        return {
            "count": n,
            "error_count": errs,
            "error_rate": errs / n,
            "total_ms": tot,
            "avg_ms": tot / n,
            "p50_ms": self._pct(durs, 0.50),
            "p95_ms": self._pct(durs, 0.95),
            "p99_ms": self._pct(durs, 0.99),
        }

    def top_k_slow_traces(self, tenant: str, start_ms: int, end_ms: int, k: int, min_duration_ms: float = 0.0, required_tag: tuple[str, str] | None = None) -> list[dict[str, Any]]:
        if k <= 0 or end_ms <= start_ms:
            return []
        grp: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for s in self.spans.values():
            if s["tenant"] == tenant and start_ms <= s["start_ms"] < end_ms:
                grp[s["trace_id"]].append(s)
        cands = []
        for tid, ts in grp.items():
            sids = {s["span_id"] for s in ts}
            roots = [s for s in ts if s["parent_id"] is None or s["parent_id"] not in sids] or ts
            root = min(roots, key=lambda s: (s["start_ms"], s["span_id"]))
            dur = max(s["start_ms"] + s["duration_ms"] for s in ts) - min(s["start_ms"] for s in ts)
            if dur < min_duration_ms:
                continue
            if required_tag is not None and root["tags"].get(required_tag[0]) != required_tag[1]:
                continue
            cands.append({"trace_id": tid, "root_span_id": root["span_id"], "duration_ms": float(dur), "span_count": len(ts), "tags": dict(root["tags"])})
        cands.sort(key=lambda x: (-x["duration_ms"], x["trace_id"]))
        return cands[:k]

    def critical_path(self, trace_id: str) -> dict[str, Any]:
        by_id = {sid: s for sid, s in self.spans.items() if s["trace_id"] == trace_id}
        if not by_id:
            return {"trace_id": trace_id, "total_duration_ms": 0.0, "span_ids": [], "services": []}
        ch: dict[str, list[str]] = {sid: [] for sid in by_id}
        roots = []
        for sid, s in by_id.items():
            if s["parent_id"] is not None and s["parent_id"] in by_id:
                ch[s["parent_id"]].append(sid)
            else:
                roots.append(sid)

        def better(cd, ci, bd, bi):
            if bi is None:
                return True
            if cd > bd + 1e-12:
                return True
            return abs(cd - bd) <= 1e-12 and ci < bi

        def dfs(u, vis):
            bd, bi = by_id[u]["duration_ms"], (u,)
            for v in sorted(ch[u]):
                if v in vis:
                    continue
                sd, si = dfs(v, vis | {v})
                if better(by_id[u]["duration_ms"] + sd, (u,) + si, bd, bi):
                    bd, bi = by_id[u]["duration_ms"] + sd, (u,) + si
            return bd, bi

        bd, bi = 0.0, None
        for r in sorted(roots) or sorted(by_id):
            cd, ci = dfs(r, {r})
            if better(cd, ci, bd, bi):
                bd, bi = cd, ci
        fids = list(bi or ())
        return {"trace_id": trace_id, "total_duration_ms": float(bd), "span_ids": fids, "services": [by_id[i]["service"] for i in fids]}

    def service_dependency_graph(self, tenant: str, start_ms: int, end_ms: int) -> dict[tuple[str, str], dict[str, Any]]:
        samples: dict[tuple[str, str], tuple[list[float], int]] = {}
        for s in self.spans.values():
            if s["tenant"] != tenant or not (start_ms <= s["start_ms"] < end_ms):
                continue
            pid = s["parent_id"]
            if pid is None:
                continue
            p = self.spans.get(pid)
            if p is None or p["tenant"] != tenant:
                continue
            edge = (p["service"], s["service"])
            if edge not in samples:
                samples[edge] = ([s["duration_ms"]], 1 if s["status"] == "error" else 0)
            else:
                durs, errs = samples[edge]
                durs.append(s["duration_ms"])
                if s["status"] == "error":
                    samples[edge] = (durs, errs + 1)
        return {e: {"calls": len(d), "errors": er, "p95_ms": self._pct(sorted(d), 0.95)} for e, (d, er) in samples.items()}

    def tag_value_histogram(self, tenant: str, start_ms: int, end_ms: int, tag_key: str, top_n: int = 5) -> list[tuple[str, int]]:
        if top_n <= 0 or end_ms <= start_ms:
            return []
        cnt: dict[str, int] = defaultdict(int)
        for s in self.spans.values():
            if s["tenant"] == tenant and start_ms <= s["start_ms"] < end_ms and tag_key in s["tags"]:
                cnt[s["tags"][tag_key]] += 1
        return sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[:top_n]
