"""四重旋转对称迷宫生成与 BFS 最短路径（仅用 Python 标准库）。

设计要点：
- 在 R x R（R 为奇数）的房间网格上生成“在 90° 旋转下不变”的生成树。
- 将每条无向边与其旋转 90°/180°/270° 的副本归为一个“边轨道”，
  DFS 按轨道整体开墙，并用并查集保证不产生环。
- 四个角落起点在旋转群下属于同一轨道，中心终点是旋转不动点，
  因此四个起点到终点的最短路径长度严格相等（公平性由数学结构保证，并由 BFS 验证）。
- 渲染/移动使用 (2R+1) x (2R+1) 的位图网格，1 表示可通行，0 表示墙。
"""

from __future__ import annotations

import random
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

Pos = Tuple[int, int]
Edge = Tuple[Pos, Pos]


def _canon_edge(a: Pos, b: Pos) -> Edge:
    return (a, b) if a < b else (b, a)


def _rot(pos: Pos, r: int) -> Pos:
    """房间坐标顺时针旋转 90°： (r, c) -> (c, R-1-r)。"""
    row, col = pos
    return (col, r - 1 - row)


class _DSU:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))
        self.rank = [0] * n

    def copy(self) -> "_DSU":
        d = _DSU.__new__(_DSU)
        d.parent = self.parent[:]
        d.rank = self.rank[:]
        return d

    def find(self, x: int) -> int:
        p = self.parent
        while p[x] != x:
            p[x] = p[p[x]]
            x = p[x]
        return x

    def union(self, a: int, b: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1
        return True


@dataclass
class Maze:
    seed: int
    rooms: int = 13                      # 房间网格边长，必须为奇数
    size: int = field(init=False)        # 位图边长 = 2 * rooms + 1
    grid: List[bytearray] = field(init=False)
    starts: List[Pos] = field(init=False)
    goal: Pos = field(init=False)
    dist: List[List[int]] = field(init=False)
    l_min: int = field(init=False)

    def __post_init__(self) -> None:
        if self.rooms % 2 != 1 or self.rooms < 3:
            raise ValueError("rooms 必须为不小于 3 的奇数")
        self.size = 2 * self.rooms + 1
        self.grid = self._generate()
        mid = (self.rooms - 1) // 2
        self.goal = (2 * mid + 1, 2 * mid + 1)
        corner = self.rooms - 1
        self.starts = [(1, 1), (1, 2 * corner + 1),
                       (2 * corner + 1, 2 * corner + 1), (2 * corner + 1, 1)]
        self.dist = self.bfs(self.goal)
        self.l_min = self.dist[self.starts[0][0]][self.starts[0][1]]
        if not self.check_fairness():
            raise RuntimeError("迷宫旋转对称或起点公平性验证失败")

    # ---------- 生成 ----------
    def _edge_orbit(self, edge: Edge) -> Tuple[Edge, ...]:
        a, b = edge
        out = []
        for _ in range(4):
            out.append(_canon_edge(a, b))
            a, b = _rot(a, self.rooms), _rot(b, self.rooms)
        # 去重但保持顺序
        seen = set()
        uniq = []
        for e in out:
            if e not in seen:
                seen.add(e)
                uniq.append(e)
        return tuple(uniq)

    def _generate(self) -> List[bytearray]:
        r = self.rooms
        rng = random.Random(self.seed)

        # 枚举所有候选边并计算旋转轨道
        orbit_map: Dict[Tuple[Edge, ...], int] = {}
        orbits: List[Tuple[Edge, ...]] = []
        for row in range(r):
            for col in range(r):
                if col + 1 < r:
                    orb = self._edge_orbit(((row, col), (row, col + 1)))
                    if orb not in orbit_map:
                        orbit_map[orb] = len(orbits)
                        orbits.append(orb)
                if row + 1 < r:
                    orb = self._edge_orbit(((row, col), (row + 1, col)))
                    if orb not in orbit_map:
                        orbit_map[orb] = len(orbits)
                        orbits.append(orb)

        idx = lambda pos: pos[0] * r + pos[1]
        room_to_orbits: List[List[int]] = [[] for _ in range(r * r)]
        for oi, orb in enumerate(orbits):
            for a, b in orb:
                room_to_orbits[idx(a)].append(oi)
                room_to_orbits[idx(b)].append(oi)

        dsu = _DSU(r * r)
        visited = set()

        def try_accept(oi: int) -> bool:
            nonlocal dsu
            tentative = dsu.copy()
            for a, b in orbits[oi]:
                if not tentative.union(idx(a), idx(b)):
                    return False
            # 无环，提交
            dsu = tentative
            return True

        # 按轨道做随机 DFS，倾向于生成长走廊
        stack = [rng.randrange(len(orbits))]
        while stack:
            oi = stack.pop()
            if oi in visited or not try_accept(oi):
                continue
            visited.add(oi)
            neighbours = []
            for a, b in orbits[oi]:
                for pos in (a, b):
                    neighbours.extend(j for j in room_to_orbits[idx(pos)] if j not in visited)
            rng.shuffle(neighbours)
            stack.extend(neighbours)

        # 兜底：若 DFS 未覆盖全部轨道，用 Kruskal 补齐剩余不产生环的轨道
        for oi in range(len(orbits)):
            if oi not in visited and try_accept(oi):
                visited.add(oi)

        # 房间网格 -> 位图网格
        s = self.size
        grid = [bytearray(s) for _ in range(s)]
        for row in range(r):
            for col in range(r):
                grid[2 * row + 1][2 * col + 1] = 1
        # 按被接受的轨道开墙
        for oi in visited:
            for (a, b) in orbits[oi]:
                (ar, ac), (br, bc) = a, b
                mr, mc = ar + br + 1, ac + bc + 1
                grid[mr][mc] = 1
        return grid

    # ---------- 查询 ----------
    def passable(self, pos: Pos) -> bool:
        r, c = pos
        return 0 <= r < self.size and 0 <= c < self.size and bool(self.grid[r][c])

    def bfs(self, source: Pos) -> List[List[int]]:
        dist = [[-1] * self.size for _ in range(self.size)]
        sr, sc = source
        if not self.passable(source):
            return dist
        dist[sr][sc] = 0
        q = deque([source])
        while q:
            r, c = q.popleft()
            d = dist[r][c] + 1
            for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
                if 0 <= nr < self.size and 0 <= nc < self.size and self.grid[nr][nc] and dist[nr][nc] < 0:
                    dist[nr][nc] = d
                    q.append((nr, nc))
        return dist

    def check_fairness(self) -> bool:
        """验证 90° 旋转对称与四起点到中心的最短距离完全一致。"""
        s = self.size
        for r in range(s):
            for c in range(s):
                # (r,c) 顺时针旋转 90° -> (c, s-1-r)
                if self.grid[r][c] != self.grid[c][s - 1 - r]:
                    return False
        ds = [self.dist[p[0]][p[1]] for p in self.starts]
        return all(d > 0 and d == ds[0] for d in ds)

    def next_step_toward_goal(self, pos: Pos) -> Optional[Pos]:
        """BFS 最短路的下一步（供机器人与提示功能使用）。"""
        r, c = pos
        cur = self.dist[r][c]
        if cur <= 0:
            return None
        for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
            if 0 <= nr < self.size and 0 <= nc < self.size and self.dist[nr][nc] == cur - 1:
                return (nr, nc)
        return None

    def to_dict(self) -> Dict:
        return {
            "seed": self.seed,
            "rooms": self.rooms,
            "size": self.size,
            "grid": ["".join("1" if v else "0" for v in row) for row in self.grid],
            "starts": [list(p) for p in self.starts],
            "goal": list(self.goal),
            "l_min": self.l_min,
        }


def dir_delta(direction: str) -> Optional[Pos]:
    return {"up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1)}.get(direction)


if __name__ == "__main__":
    for seed in (1, 7, 42, 2026):
        m = Maze(seed)
        print(f"seed={seed} size={m.size} l_min={m.l_min} "
              f"starts_dist={[m.dist[p[0]][p[1]] for p in m.starts]} fair={m.check_fairness()}")
    m = Maze(42)
    for row in m.grid:
        print("".join("  " if v else "██" for v in row))
