"""评分公式、Elo 天梯积分与 JSON 战绩持久化（仅用 Python 标准库）。

单局表现分（满分 100）= 名次分 50 + 效率分 30 + 速度分 20 - 惩罚分
- 名次分：第 1/2/3/4 名得 50/40/30/20；未完赛按进度给 0~15 分。
- 效率分：30 * (L_min / 实际步数)，L_min 为 BFS 最短路径长度，上限 30。
- 速度分：20 * (第一名用时 / 本人用时)，未完赛为 0。
- 惩罚分：撞墙与无效方向输入每次 -1，单局最多扣 10 分。
- 同分裁决：用时短者优先 -> 步数少者优先 -> 到达先后。
- 天梯分：四人局名次两两结算 Elo（K=32，初始 1000），取 3 次两两结算的平均值。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

INITIAL_RATING = 1000.0
ELO_K = 32.0
RANK_POINTS = (50.0, 40.0, 30.0, 20.0)
MAX_PENALTY = 10.0


@dataclass
class PlayerStats:
    name: str
    rating: float = INITIAL_RATING
    wins: int = 0
    matches: int = 0
    total_score: float = 0.0
    best_time: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rating": round(self.rating, 2),
            "wins": self.wins,
            "matches": self.matches,
            "avg_score": round(self.total_score / self.matches, 2) if self.matches else 0.0,
            "best_time": round(self.best_time, 3) if self.best_time is not None else None,
        }


@dataclass
class SeatScore:
    player_id: str
    name: str
    seat: int
    finished: bool
    rank: int
    time: Optional[float]
    steps: int
    invalid: int
    progress: float
    l_min: int
    rank_score: float = 0.0
    efficiency_score: float = 0.0
    speed_score: float = 0.0
    penalty: float = 0.0
    total_score: float = 0.0
    elo_before: float = INITIAL_RATING
    elo_after: float = INITIAL_RATING
    elo_delta: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "player_id": self.player_id,
            "name": self.name,
            "seat": self.seat,
            "finished": self.finished,
            "rank": self.rank,
            "time": round(self.time, 3) if self.time is not None else None,
            "steps": self.steps,
            "invalid": self.invalid,
            "progress": round(self.progress, 4),
            "rank_score": round(self.rank_score, 2),
            "efficiency_score": round(self.efficiency_score, 2),
            "speed_score": round(self.speed_score, 2),
            "penalty": round(self.penalty, 2),
            "total_score": round(self.total_score, 2),
            "elo_before": round(self.elo_before, 2),
            "elo_after": round(self.elo_after, 2),
            "elo_delta": round(self.elo_delta, 2),
        }


def expected_score(r_self: float, r_opp: float) -> float:
    return 1.0 / (1.0 + 10.0 ** ((r_opp - r_self) / 400.0))


def settle_match(entries: List[Dict[str, Any]], l_min: int, ratings: Dict[str, float]) -> List[SeatScore]:
    """按最终名次排序并计算单局得分与 Elo 变化。

    entries 每项需包含: player_id, name, seat, finished, time, steps, invalid, progress, arrival_order
    """
    ordered = sorted(
        entries,
        key=lambda e: (
            0 if e["finished"] else 1,
            e["time"] if e["finished"] and e["time"] is not None else float("inf"),
            -(e["progress"] if not e["finished"] else 0.0),
            e["steps"],
            e.get("arrival_order", 9999),
        ),
    )
    finishers = [e for e in ordered if e["finished"]]
    winner_time = min((e["time"] for e in finishers if e["time"] is not None), default=None)

    results: List[SeatScore] = []
    for rank, e in enumerate(ordered, start=1):
        finished = bool(e["finished"])
        steps = max(1, int(e["steps"]))
        invalid = int(e["invalid"])
        progress = max(0.0, min(1.0, float(e["progress"])))
        if finished:
            rank_score = RANK_POINTS[rank - 1] if rank <= len(RANK_POINTS) else 20.0
        else:
            rank_score = 15.0 * progress
        efficiency = min(30.0, 30.0 * (l_min / steps))
        if finished and winner_time and e["time"] and e["time"] > 0:
            speed = min(20.0, 20.0 * (winner_time / e["time"]))
        else:
            speed = 0.0
        penalty = min(MAX_PENALTY, float(invalid))
        total = max(0.0, rank_score + efficiency + speed - penalty)
        results.append(SeatScore(
            player_id=e["player_id"], name=e["name"], seat=e["seat"],
            finished=finished, rank=rank, time=e["time"], steps=steps,
            invalid=invalid, progress=progress, l_min=l_min,
            rank_score=rank_score, efficiency_score=efficiency,
            speed_score=speed, penalty=penalty, total_score=total,
        ))

    # 四人局按名次两两结算 Elo，取平均
    n = len(results)
    for i, a in enumerate(results):
        r_before = ratings.get(a.player_id, INITIAL_RATING)
        a.elo_before = r_before
        if n <= 1:
            a.elo_after = r_before
            a.elo_delta = 0.0
            continue
        deltas = []
        for j, b in enumerate(results):
            if i == j:
                continue
            r_opp = ratings.get(b.player_id, INITIAL_RATING)
            s = 1.0 if i < j else 0.0
            deltas.append(ELO_K * (s - expected_score(r_before, r_opp)))
        a.elo_delta = sum(deltas) / len(deltas)
        a.elo_after = r_before + a.elo_delta
    return results


class StatsStore:
    """线程安全的玩家战绩与历史对局 JSON 存储。"""

    def __init__(self, data_dir: str) -> None:
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.player_file = os.path.join(data_dir, "players.json")
        self.history_file = os.path.join(data_dir, "history.json")
        self.lock = threading.RLock()
        self.players: Dict[str, PlayerStats] = {}
        self.history: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        with self.lock:
            if os.path.exists(self.player_file):
                try:
                    with open(self.player_file, "r", encoding="utf-8") as f:
                        raw = json.load(f)
                    for key, val in raw.items():
                        self.players[key] = PlayerStats(
                            name=val.get("name", key),
                            rating=float(val.get("rating", INITIAL_RATING)),
                            wins=int(val.get("wins", 0)),
                            matches=int(val.get("matches", 0)),
                            total_score=float(val.get("total_score", 0.0)),
                            best_time=val.get("best_time"),
                        )
                except (OSError, ValueError, TypeError):
                    self.players = {}
            if os.path.exists(self.history_file):
                try:
                    with open(self.history_file, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, list):
                        self.history = data[-200:]
                except (OSError, ValueError, TypeError):
                    self.history = []

    @staticmethod
    def _atomic_write(path: str, obj: Any) -> None:
        fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def get_stats(self, player_id: str, name: str) -> PlayerStats:
        with self.lock:
            if player_id not in self.players:
                self.players[player_id] = PlayerStats(name=name)
            return self.players[player_id]

    def ratings(self) -> Dict[str, float]:
        with self.lock:
            return {pid: ps.rating for pid, ps in self.players.items()}

    def apply_match(self, results: List[SeatScore], room_id: str, seed: int, l_min: int) -> None:
        with self.lock:
            for r in results:
                st = self.get_stats(r.player_id, r.name)
                st.name = r.name
                st.rating = r.elo_after
                st.wins += 1 if r.rank == 1 else 0
                st.matches += 1
                st.total_score += r.total_score
                if r.finished and r.time is not None:
                    st.best_time = r.time if st.best_time is None else min(st.best_time, r.time)
            record = {
                "time": time.time(),
                "room_id": room_id,
                "seed": seed,
                "l_min": l_min,
                "results": [r.to_dict() for r in results],
            }
            self.history.append(record)
            self.history = self.history[-200:]
            self._atomic_write(self.player_file, {
                pid: {
                    "name": ps.name, "rating": round(ps.rating, 2),
                    "wins": ps.wins, "matches": ps.matches,
                    "total_score": round(ps.total_score, 2),
                    "best_time": round(ps.best_time, 3) if ps.best_time is not None else None,
                }
                for pid, ps in self.players.items()
            })
            self._atomic_write(self.history_file, self.history)

    def leaderboard(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self.lock:
            ranked = [(pid, ps) for pid, ps in self.players.items()
                      if not pid.startswith("bot_")]
            ranked.sort(key=lambda kv: (-kv[1].rating, kv[1].name))
            return [{"name": ps.name, "player_id": pid, **ps.to_dict()}
                    for pid, ps in ranked[:limit]]


if __name__ == "__main__":
    entries = [
        dict(player_id="A", name="Alice", seat=0, finished=True, time=12.0, steps=22, invalid=1, progress=1.0, arrival_order=1),
        dict(player_id="B", name="Bob", seat=1, finished=True, time=14.5, steps=26, invalid=3, progress=1.0, arrival_order=2),
        dict(player_id="C", name="Carol", seat=2, finished=False, time=None, steps=40, invalid=8, progress=0.8, arrival_order=9),
        dict(player_id="D", name="Dave", seat=3, finished=False, time=None, steps=60, invalid=2, progress=0.5, arrival_order=10),
    ]
    out = settle_match(entries, 20, {e["player_id"]: 1000.0 for e in entries})
    for r in out:
        print(r.to_dict())
    print("Elo 增量和 =", round(sum(r.elo_delta for r in out), 6))
