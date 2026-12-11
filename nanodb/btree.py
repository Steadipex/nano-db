"""An in-memory B+ tree with linked leaves and duplicate-key row-id buckets."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

@dataclass
class Node:
    leaf: bool
    keys: list = field(default_factory=list)
    values: list = field(default_factory=list)
    next: object = None

class BPlusTree:
    def __init__(self, order=32):
        if order < 3:
            raise ValueError('order must be at least 3')
        self.order = order
        self.root = Node(True)

    def _leaf(self, key):
        node = self.root
        while not node.leaf:
            node = node.values[bisect_right(node.keys, key)]
        return node

    def insert(self, key, row_id):
        if key is None:
            return
        split = self._insert(self.root, key, row_id)
        if split:
            pivot, right = split
            self.root = Node(False, [pivot], [self.root, right])

    def _insert(self, node, key, row_id):
        if node.leaf:
            i = bisect_left(node.keys, key)
            if i < len(node.keys) and node.keys[i] == key:
                node.values[i].add(row_id)
                return None
            node.keys.insert(i, key)
            node.values.insert(i, {row_id})
            if len(node.keys) <= self.order:
                return None
            mid = len(node.keys) // 2
            right = Node(True, node.keys[mid:], node.values[mid:], node.next)
            node.keys, node.values, node.next = node.keys[:mid], node.values[:mid], right
            return right.keys[0], right
        i = bisect_right(node.keys, key)
        split = self._insert(node.values[i], key, row_id)
        if not split:
            return None
        pivot, right = split
        node.keys.insert(i, pivot)
        node.values.insert(i + 1, right)
        if len(node.keys) <= self.order:
            return None
        mid = len(node.keys) // 2
        pivot = node.keys[mid]
        right = Node(False, node.keys[mid+1:], node.values[mid+1:])
        node.keys, node.values = node.keys[:mid], node.values[:mid+1]
        return pivot, right

    def remove(self, key, row_id):
        # Retain empty key slots so separator bounds remain valid. Rebuild on reopen.
        if key is None:
            return
        leaf = self._leaf(key)
        i = bisect_left(leaf.keys, key)
        if i < len(leaf.keys) and leaf.keys[i] == key:
            leaf.values[i].discard(row_id)

    def get(self, key):
        if key is None:
            return set()
        leaf = self._leaf(key)
        i = bisect_left(leaf.keys, key)
        return set(leaf.values[i]) if i < len(leaf.keys) and leaf.keys[i] == key else set()

    def range(self, low=None, high=None, include_low=True, include_high=True):
        node = self._leaf(low) if low is not None else self.root
        while not node.leaf:
            node = node.values[0]
        result = set()
        while node is not None:
            for k, ids in zip(node.keys, node.values):
                if low is not None and (k < low or (k == low and not include_low)):
                    continue
                if high is not None and (k > high or (k == high and not include_high)):
                    return result
                result.update(ids)
            node = node.next
        return result
