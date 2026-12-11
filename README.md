# NanoDB

**A relational database engine built from scratch in Python.** Learn how SQL becomes an execution plan, how B+ trees reduce the search space, and how a write-ahead log preserves committed transactions after process failure.

No SQLite, PostgreSQL, SQL parser library, ORM, or runtime dependencies. NanoDB is an educational, single-connection engine, not a production database.

## Quick start (Windows / macOS / Linux)

Install Python 3.10 or newer. Open a terminal in this folder (the one containing `pyproject.toml`). No installation is required.

```powershell
python -m nanodb demo_data -f examples/demo.sql
python -m nanodb demo_data
```

The first command creates a sample database, inserts sample records, demonstrates a query plan, a join, aggregation, rollback, and checkpointing. Run it only on a fresh directory; a second execution will encounter existing tables. The second opens the interactive console.

```sql
SHOW TABLES;
SELECT * FROM students;
EXPLAIN SELECT name FROM students WHERE cgpa >= 9;
SELECT name, cgpa FROM students WHERE cgpa >= 9 ORDER BY cgpa DESC;
```

End interactive SQL with a semicolon. `.help`, `.tables`, `.checkpoint`, and `.quit` are console commands. A new database can be created simply by using a different directory name.

Optional installation (`pip install -e .`) exposes the `nanodb` command; this may download build tooling, but the direct Python command requires no downloads.

## Architecture

```mermaid
flowchart TD
    A[SQL console / Python API] --> B[Tokenizer and recursive-descent parser]
    B --> C[Schema binding and query planner]
    C --> D[Relational execution engine]
    D --> E[Table rows in memory]
    D --> F[B+ tree indexes]
    D --> G[Copy-on-write transaction state]
    G --> H[Checksummed WAL and fsync]
    H --> I[Committed state]
    I --> J[Atomic snapshot checkpoint]
    J --> K[Disk]
    H --> K
    K --> L[Startup recovery]
    L --> E
```

| Module | Responsibility |
|---|---|
| `parser.py` | Tokenization, typed literals, recursive-descent predicates and statement parsing |
| `engine.py` | Schema binding, CRUD, constraints, candidate selection, joins, aggregation, sorting, transactions |
| `btree.py` | B+ tree node splitting, leaf links, duplicate-key row ID buckets, point and range queries |
| `storage.py` | Binary framing, CRC32, WAL commit, checkpoint, recovery, exclusive process lock |
| `cli.py` | Interactive console, SQL script execution, tabular results |
| `tests/` | Automated behavioral, persistence, crash-recovery and index tests |

## Supported SQL

- `CREATE TABLE`, `DROP TABLE`, column types `INTEGER`, `REAL`, `TEXT`, `BOOLEAN` (aliases `INT`, `FLOAT`, `BOOL`).
- Column constraints: `PRIMARY KEY` (single column), `NOT NULL`, `UNIQUE`. Multiple NULLs allowed in a nullable unique column.
- `INSERT INTO ... VALUES` with multiple rows and optional column list; `UPDATE ... SET`; `DELETE FROM`.
- `SELECT`, column projections, `DISTINCT`, `WHERE`, comparison operators, `AND`, `OR`, `NOT`, `IS NULL`, `IS NOT NULL`, parentheses.
- `INNER JOIN` / `JOIN ... ON`, qualified column names, `GROUP BY`, `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, `AS` output aliases, `ORDER BY`, `LIMIT`, `OFFSET`.
- `CREATE [UNIQUE] INDEX ... ON table(column)`, `DROP INDEX`, `EXPLAIN SELECT`.
- `BEGIN`, `COMMIT`, `ROLLBACK`, `CHECKPOINT`, `SHOW TABLES`, `DESCRIBE table`.

Examples:

```sql
CREATE TABLE accounts (id INTEGER PRIMARY KEY, owner TEXT NOT NULL, balance REAL);
INSERT INTO accounts VALUES (1, 'Alice', 1000), (2, 'Bob', 500);
CREATE INDEX balance_idx ON accounts(balance);
EXPLAIN SELECT * FROM accounts WHERE balance >= 700;
BEGIN;
UPDATE accounts SET balance = 800 WHERE id = 1;
UPDATE accounts SET balance = 700 WHERE id = 2;
COMMIT;
SELECT SUM(balance) AS total FROM accounts;
```

## Python API

```python
from nanodb import Database

with Database('my_data') as db:
    db.execute('CREATE TABLE books (id INT PRIMARY KEY, title TEXT)')
    db.execute("INSERT INTO books VALUES (1, 'Database Internals')")
    result = db.execute('SELECT * FROM books')
    print(result.columns, result.rows)
    print(result.dicts())
    db.checkpoint()
```

`execute` accepts one SQL statement; `executescript` executes multiple statements in order, not atomically unless explicitly enclosed in a transaction. A failing statement leaves its prior transaction state unchanged. Closing a database rolls back pending changes. SQL is intended for trusted input; this version does not implement parameter binding.

## How the storage works

A database directory holds `wal.ndb`, `snapshot.ndb` (after checkpoint), and `database.lock`.

1. Each successful write builds a new table state without changing committed state.
2. A transaction groups logical operations into one WAL record. The record contains a magic value, payload length, CRC32 checksum, and JSON payload with a sequence number.
3. The log is flushed and `fsync` is called before the new state becomes committed in memory.
4. On startup the engine loads the latest snapshot and replays later committed records. An incomplete trailing record is truncated; a checksum mismatch is reported rather than silently ignored.
5. `CHECKPOINT` writes and syncs a temporary snapshot, atomically replaces the old snapshot, and truncates the WAL. Sequence numbers prevent duplicate replay if the process dies between these steps.

A B+ tree keeps sorted keys and buckets of internal row IDs. Internal nodes route lookups using binary search; leaf links support ranges. The planner recognizes indexed comparisons and combines candidate sets for AND / OR where safe, then applies the original predicate. `EXPLAIN` reports actual candidate counts, not a cost estimate. Primary keys and unique constraints automatically create indexes. Indexes are rebuilt from table rows on startup and after row mutations in this version, rather than maintained as disk pages.

## Testing and benchmarking

```powershell
python -m unittest discover -s tests -v
python benchmark.py --rows 20000 --queries 100
```

The benchmark uses the same seeded lookup keys before and after creating an index, validates every query result, and reports median lookup latency and candidate counts. It uses a temporary database and includes SQL parsing, planning and execution. It does not compare NanoDB against production database products. Run it on your own laptop before putting timing results on your resume.

## Scope and trade-offs

This is a working educational v1, not a general-purpose replacement for SQLite or PostgreSQL. It loads all rows and indexes into memory; index rebuilds on writes are expensive. One process can open a database at a time; the Python API is not thread-safe. There is no multi-user MVCC, page cache, foreign-key enforcement, outer joins, subqueries, arithmetic expressions, prepared statements, query cost optimizer, replication, encryption or authentication. Joins are nested loops. The B+ tree is in memory and is not an on-disk index; deletion in its standalone implementation retains empty key slots. No claim is made about power-loss durability on every filesystem or OS. CRC32 detects accidental corruption, not malicious tampering. Windows compatibility is designed in but the included local test run was performed on Linux; the CI matrix is provided for verification.

## Next engineering milestones

- Fixed-size disk pages, slotted records, buffer pool and LRU eviction.
- Disk-resident B+ tree with incremental updates, merging and rebalancing.
- Cost-based query optimizer with statistics and hash joins.
- Multi-client concurrency with MVCC and isolation-level tests.
- Parameterized SQL and a broader conformance suite.

## Resume description (after understanding and testing your project)

**NanoDB — From-Scratch Relational Database Engine** | Python, SQL, B+ Trees, WAL, DBMS Internals
- Built a relational execution engine supporting typed tables, CRUD, joins, aggregation and transactional SQL without external database libraries.
- Implemented B+ tree point/range indexing and predicate-aware query planning with EXPLAIN diagnostics.
- Designed checksummed write-ahead logging, atomic checkpoints and crash-recovery tests for committed transactions.
- Benchmarked indexed versus full-scan lookups using reproducible workloads and correctness assertions.

Understand and modify the implementation yourself before presenting it as your own work in interviews. Add your locally reproduced metrics, not invented numbers.
