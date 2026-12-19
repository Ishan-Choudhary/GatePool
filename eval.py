#!/usr/bin/env python3
"""GatePool local discrete-event pooling benchmark.

Runs entirely in memory with the Python standard library: no API Gateway,
Cognito, DynamoDB, S3, Textract, or any other AWS calls are made.
"""

from __future__ import annotations

import argparse
import heapq
import json
import random
import statistics
from dataclasses import dataclass, field
from typing import Any, Optional

HUB_WEIGHTS: tuple[tuple[str, float], ...] = (
    ("GUNDAVALI_METRO", 0.55),
    ("DN_NAGAR_METRO", 0.25),
    ("ANDHERI_STATION", 0.20),
)

# Values match the solo vs pooled fare examples shown in frontend/src/pages/Dispatch.jsx.
HUB_SOLO_FARE: dict[str, float] = {
    "GUNDAVALI_METRO": 96.0,
    "DN_NAGAR_METRO": 120.0,
    "ANDHERI_STATION": 105.0,
}

TARGET_SIZE = 3
PARTIAL_WINDOW_SECONDS = 5 * 60


@dataclass
class Student:
    student_id: int
    arrival_s: float
    hub: str
    women_only: bool


@dataclass
class Pool:
    pool_id: int
    hub: str
    women_only: bool
    created_at: float
    riders: list[Student] = field(default_factory=list)
    status: str = "SEARCHING"
    expires_at: Optional[float] = None


@dataclass
class BenchmarkSummary:
    students: int
    wave_minutes: float
    seed: int
    women_only_share: float
    matched_riders: int
    unmatched_riders: int
    matched_pools: int
    expired_partial_pools: int
    match_efficiency_pct: float
    mean_wait_minutes: float
    p95_wait_minutes: float
    matched_solo_baseline_inr: float
    pooled_fare_inr: float
    total_saved_inr: float
    savings_vs_matched_solo_pct: float
    all_riders_solo_baseline_inr: float
    savings_vs_all_riders_pct: float
    per_hub_matched: dict[str, int]
    per_hub_arrivals: dict[str, int]


def _allocate_counts(total: int, weighted_hubs: tuple[tuple[str, float], ...]) -> dict[str, int]:
    """Allocate an exact integer headcount using largest remainders."""
    raw = {hub: total * weight for hub, weight in weighted_hubs}
    counts = {hub: int(value) for hub, value in raw.items()}
    remainder = total - sum(counts.values())
    ranked = sorted(weighted_hubs, key=lambda item: raw[item[0]] - counts[item[0]], reverse=True)
    for hub, _ in ranked[:remainder]:
        counts[hub] += 1
    return counts


def _build_students(
    total: int,
    wave_seconds: float,
    seed: int,
    women_only_share: float,
) -> list[Student]:
    rng = random.Random(seed)
    counts = _allocate_counts(total, HUB_WEIGHTS)
    hubs: list[str] = []
    for hub, _ in HUB_WEIGHTS:
        hubs.extend([hub] * counts[hub])
    rng.shuffle(hubs)

    women_only_count = round(total * women_only_share)
    women_only_flags = [True] * women_only_count + [False] * (total - women_only_count)
    rng.shuffle(women_only_flags)

    # Stratified jittered arrivals keep the full 15-minute exit wave represented
    # while avoiding an artificial single-file burst.
    arrival_times = sorted(
        ((index + rng.random()) * wave_seconds / total)
        for index in range(total)
    )

    return [
        Student(
            student_id=index,
            arrival_s=arrival_times[index],
            hub=hubs[index],
            women_only=women_only_flags[index],
        )
        for index in range(total)
    ]


def run_simulation(
    students: int,
    wave_minutes: float,
    seed: int,
    women_only_share: float,
) -> BenchmarkSummary:
    wave_seconds = wave_minutes * 60
    roster = _build_students(students, wave_seconds, seed, women_only_share)

    # Event tuple: (time, priority, sequence, kind, payload). Arrivals sort before
    # an expiry at the exact same timestamp.
    events: list[tuple[float, int, int, str, Any]] = []
    sequence = 0
    for student in roster:
        heapq.heappush(events, (student.arrival_s, 0, sequence, "arrival", student))
        sequence += 1

    open_pools: dict[tuple[str, bool], Optional[Pool]] = {}
    next_pool_id = 1
    matched_pools: list[Pool] = []
    expired_pools: list[Pool] = []
    matched_waits_s: list[float] = []
    unmatched_riders: list[Student] = []
    per_hub_matched = {hub: 0 for hub, _ in HUB_WEIGHTS}
    per_hub_arrivals = {hub: 0 for hub, _ in HUB_WEIGHTS}
    for student in roster:
        per_hub_arrivals[student.hub] += 1

    while events:
        _, _, _, kind, payload = heapq.heappop(events)

        if kind == "arrival":
            student: Student = payload
            key = (student.hub, student.women_only)
            pool = open_pools.get(key)

            if pool is None:
                pool = Pool(
                    pool_id=next_pool_id,
                    hub=student.hub,
                    women_only=student.women_only,
                    created_at=student.arrival_s,
                    riders=[student],
                )
                next_pool_id += 1
                open_pools[key] = pool
                continue

            pool.riders.append(student)
            if len(pool.riders) == 2:
                pool.status = "PARTIAL_OPEN"
                pool.expires_at = student.arrival_s + PARTIAL_WINDOW_SECONDS
                heapq.heappush(
                    events,
                    (pool.expires_at, 1, sequence, "expiry", pool),
                )
                sequence += 1
            elif len(pool.riders) >= TARGET_SIZE:
                pool.status = "MATCHED"
                pool.expires_at = None
                matched_pools.append(pool)
                open_pools[key] = None
                for rider in pool.riders:
                    wait_s = student.arrival_s - rider.arrival_s
                    matched_waits_s.append(wait_s)
                    per_hub_matched[rider.hub] += 1
            continue

        # Expiry event for a PARTIAL_OPEN room that never found a third rider.
        expiring_pool: Pool = payload
        key = (expiring_pool.hub, expiring_pool.women_only)
        if (
            open_pools.get(key) is not expiring_pool
            or expiring_pool.status != "PARTIAL_OPEN"
        ):
            continue
        expiring_pool.status = "EXPIRED"
        open_pools[key] = None
        expired_pools.append(expiring_pool)
        unmatched_riders.extend(expiring_pool.riders)

    # Any SEARCHING pool left at the end never found a second rider.
    for pool in open_pools.values():
        if pool is not None and pool.status == "SEARCHING":
            unmatched_riders.extend(pool.riders)

    matched_riders = len(matched_waits_s)
    unmatched_count = len(unmatched_riders)
    match_efficiency_pct = (matched_riders / students * 100.0) if students else 0.0

    if matched_waits_s:
        mean_wait_minutes = statistics.mean(matched_waits_s) / 60.0
        sorted_waits = sorted(matched_waits_s)
        p95_index = min(len(sorted_waits) - 1, int(len(sorted_waits) * 0.95))
        p95_wait_minutes = sorted_waits[p95_index] / 60.0
    else:
        mean_wait_minutes = 0.0
        p95_wait_minutes = 0.0

    matched_solo_baseline = 0.0
    pooled_fare = 0.0
    for pool in matched_pools:
        solo_fare = HUB_SOLO_FARE[pool.hub]
        for _ in pool.riders:
            matched_solo_baseline += solo_fare
            pooled_fare += solo_fare / len(pool.riders)

    total_saved = matched_solo_baseline - pooled_fare
    all_solo_baseline = sum(HUB_SOLO_FARE[student.hub] for student in roster)
    savings_vs_matched = (
        total_saved / matched_solo_baseline * 100.0
        if matched_solo_baseline > 0
        else 0.0
    )
    savings_vs_all = (
        total_saved / all_solo_baseline * 100.0
        if all_solo_baseline > 0
        else 0.0
    )

    return BenchmarkSummary(
        students=students,
        wave_minutes=wave_minutes,
        seed=seed,
        women_only_share=women_only_share,
        matched_riders=matched_riders,
        unmatched_riders=unmatched_count,
        matched_pools=len(matched_pools),
        expired_partial_pools=len(expired_pools),
        match_efficiency_pct=match_efficiency_pct,
        mean_wait_minutes=mean_wait_minutes,
        p95_wait_minutes=p95_wait_minutes,
        matched_solo_baseline_inr=matched_solo_baseline,
        pooled_fare_inr=pooled_fare,
        total_saved_inr=total_saved,
        savings_vs_matched_solo_pct=savings_vs_matched,
        all_riders_solo_baseline_inr=all_solo_baseline,
        savings_vs_all_riders_pct=savings_vs_all,
        per_hub_matched=per_hub_matched,
        per_hub_arrivals=per_hub_arrivals,
    )


def _print_report(summary: BenchmarkSummary) -> None:
    print("GatePool Local Pooling Benchmark")
    print("=" * 34)
    print(
        f"Students: {summary.students} | Wave: {summary.wave_minutes:.1f} min | "
        f"Seed: {summary.seed}"
    )
    print(
        "Rules: 3-seat target | 5-min PARTIAL_OPEN window | MATCHED lock | "
        "equal fare split"
    )
    print(
        f"Partition: WOMEN_ONLY opt-in share {summary.women_only_share:.0%} | "
        "local zero-cost DES (no AWS calls)"
    )
    print()
    print(
        f"Matched riders: {summary.matched_riders}/{summary.students} "
        f"({summary.match_efficiency_pct:.1f}%)"
    )
    print(f"Match efficiency: {summary.match_efficiency_pct:.1f}%")
    print(
        f"Mean wait delay: {summary.mean_wait_minutes:.2f} min "
        f"(p95: {summary.p95_wait_minutes:.2f} min)"
    )
    print(
        f"Matched pools: {summary.matched_pools} x 3-seat | "
        f"Expired partial pools: {summary.expired_partial_pools}"
    )
    print()
    print(f"Matched solo baseline: ₹{summary.matched_solo_baseline_inr:,.2f}")
    print(f"Pooled fares paid: ₹{summary.pooled_fare_inr:,.2f}")
    print(
        f"Total saved: ₹{summary.total_saved_inr:,.2f} "
        f"({summary.savings_vs_matched_solo_pct:.1f}% vs matched solo fares)"
    )
    print(
        f"Savings across all {summary.students} students' solo baseline: "
        f"₹{summary.total_saved_inr:,.2f} ({summary.savings_vs_all_riders_pct:.1f}%)"
    )
    print()
    print("Per-hub matched / arrivals:")
    for hub, _ in HUB_WEIGHTS:
        print(
            f"  {hub}: {summary.per_hub_matched[hub]}/"
            f"{summary.per_hub_arrivals[hub]}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--students", type=int, default=250, help="Number of students")
    parser.add_argument(
        "--wave-minutes", type=float, default=15.0, help="Exit wave length in minutes"
    )
    parser.add_argument("--seed", type=int, default=2026, help="Deterministic RNG seed")
    parser.add_argument(
        "--women-only-share",
        type=float,
        default=0.30,
        help="Share of riders opting into the WOMEN_ONLY partition (0..1)",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON summary only")
    args = parser.parse_args()

    if args.students <= 0:
        parser.error("--students must be greater than 0")
    if args.wave_minutes <= 0:
        parser.error("--wave-minutes must be greater than 0")
    if not 0.0 <= args.women_only_share <= 1.0:
        parser.error("--women-only-share must be between 0 and 1")

    summary = run_simulation(
        students=args.students,
        wave_minutes=args.wave_minutes,
        seed=args.seed,
        women_only_share=args.women_only_share,
    )

    if args.json:
        print(json.dumps(summary.__dict__, indent=2))
    else:
        _print_report(summary)


if __name__ == "__main__":
    main()
