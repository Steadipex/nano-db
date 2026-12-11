import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from nanodb import Database, SQLError, ConstraintError, StorageError
from nanodb.btree import BPlusTree
from nanodb.storage import frame

class BTreeTest(unittest.TestCase):
    def test_split_range_duplicate_and_delete(self):
        r=random.Random(42); tree=BPlusTree(4); ref={}
        for rid in range(3000):
            key=r.randrange(800); tree.insert(key,rid); ref.setdefault(key,set()).add(rid)
        for k in range(800): self.assertEqual(tree.get(k),ref.get(k,set()))
        for low,high in [(0,20),(200,600),(799,810),(500,500)]:
            self.assertEqual(tree.range(low,high,False,True),set().union(*(v for k,v in ref.items() if low<k<=high)))
        for k,ids in ref.items():
            for rid in ids: tree.remove(k,rid)
        self.assertEqual(tree.range(),set())
        tree.insert(415,9999); self.assertEqual(tree.get(415),{9999})

class DatabaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.path=Path(self.tmp.name)/'db'; self.db=Database(self.path)
        self.db.executescript("CREATE TABLE people (id INT PRIMARY KEY, name TEXT NOT NULL, score REAL, active BOOLEAN); INSERT INTO people VALUES (1,'Ana',9.0,TRUE),(2,'Ben',8.0,FALSE),(3,'Cara',NULL,TRUE);")
    def tearDown(self): self.db.close(); self.tmp.cleanup()
    def rows(self,sql): return self.db.execute(sql).rows
    def test_sql_and_types(self):
        self.assertEqual(self.rows('SELECT name FROM people WHERE score >= 8 ORDER BY score DESC LIMIT 1'),[('Ana',)])
        self.assertEqual(self.rows('SELECT name FROM people WHERE NOT (score < 9) ORDER BY id'),[('Ana',)])
        self.assertEqual(self.rows('SELECT id FROM people WHERE score IS NULL'),[(3,)])
        self.assertEqual(self.rows('SELECT id FROM people WHERE score = NULL'),[])
        self.db.execute("INSERT INTO people (id,name,active) VALUES (4,'O''Neil',FALSE)")
        self.assertEqual(self.rows('SELECT name FROM people WHERE id=4'),[("O'Neil",)])
        with self.assertRaises(ConstraintError): self.db.execute("INSERT INTO people VALUES (5,'X','bad',TRUE)")
        with self.assertRaises(SQLError): self.db.execute('SELECT missing FROM people WHERE id=999')
    def test_constraints_statement_atomic(self):
        with self.assertRaises(ConstraintError): self.db.execute("INSERT INTO people VALUES (4,'X',1,TRUE),(1,'Y',2,FALSE)")
        self.assertEqual(self.rows('SELECT COUNT(*) FROM people'),[(3,)])
        with self.assertRaises(ConstraintError): self.db.execute('UPDATE people SET id=1 WHERE id=2')
        self.assertEqual(self.rows('SELECT id FROM people ORDER BY id'),[(1,),(2,),(3,)])
        self.db.execute('CREATE UNIQUE INDEX ux_name ON people(name)')
        with self.assertRaises(ConstraintError): self.db.execute("UPDATE people SET name='Ana' WHERE id=2")
        self.db.execute('DROP INDEX ux_name')
        self.db.execute("UPDATE people SET name='Ana' WHERE id=2")
        self.assertEqual(self.rows('SELECT DISTINCT name FROM people ORDER BY name'),[('Ana',),('Cara',)])
    def test_transactions(self):
        self.db.execute('BEGIN'); self.db.execute('DELETE FROM people WHERE id=2'); self.db.execute('UPDATE people SET score=10 WHERE id=1')
        self.assertEqual(self.rows('SELECT COUNT(*) FROM people'),[(2,)])
        self.db.execute('ROLLBACK'); self.assertEqual(self.rows('SELECT COUNT(*) FROM people'),[(3,)])
        self.db.execute('BEGIN'); self.db.execute('DELETE FROM people WHERE id=2'); self.db.execute('COMMIT')
        self.db.close(); self.db=Database(self.path)
        self.assertEqual(self.rows('SELECT id FROM people ORDER BY id'),[(1,),(3,)])
    def test_index_and_planner(self):
        q='SELECT id FROM people WHERE score >= 8 AND id < 3 ORDER BY id'
        before=self.rows(q); self.db.execute('CREATE INDEX score_idx ON people(score)')
        self.assertEqual(before,self.rows(q)); self.assertIn('INDEX score_idx',self.rows('EXPLAIN '+q)[0][0])
        self.db.execute('UPDATE people SET score=4 WHERE id=1'); self.assertEqual(self.rows(q),[(2,)])
        self.db.execute('DELETE FROM people WHERE score >= 8'); self.assertEqual(self.rows(q),[])
    def test_join_group_order(self):
        self.db.executescript('CREATE TABLE awards (pid INTEGER,points INTEGER); INSERT INTO awards VALUES (1,3),(1,5),(2,9);')
        self.assertEqual(self.rows('SELECT people.name, SUM(awards.points) AS total FROM people JOIN awards ON people.id=awards.pid GROUP BY people.name ORDER BY total DESC'),[('Ben',9),('Ana',8)])
        self.assertEqual(self.rows('SELECT COUNT(score), AVG(score), MIN(score), MAX(score) FROM people'),[(2,8.5,8.0,9.0)])
        self.assertEqual(self.rows('SELECT COUNT(*),SUM(score) FROM people WHERE id=100'),[(0,None)])
        with self.assertRaises(SQLError): self.db.execute('SELECT name,COUNT(*) FROM people')
    def test_checkpoint_and_tail_recovery(self):
        self.db.checkpoint(); self.db.execute('DELETE FROM people WHERE id=3'); self.db.close()
        wal=self.path/'wal.ndb'; size=wal.stat().st_size
        with wal.open('ab') as f: f.write(frame({'seq':999,'ops':[]})[:18])
        self.db=Database(self.path); self.assertEqual(wal.stat().st_size,size)
        self.assertEqual(self.rows('SELECT id FROM people ORDER BY id'),[(1,),(2,)])
        self.db.checkpoint(); self.assertEqual(wal.stat().st_size,0)
    def test_lock_and_rollback_on_close(self):
        with self.assertRaises(StorageError): Database(self.path)
        self.db.execute('BEGIN'); self.db.execute('DELETE FROM people'); self.db.close()
        self.db=Database(self.path); self.assertEqual(self.rows('SELECT COUNT(*) FROM people'),[(3,)])
    def test_corruption_detected(self):
        self.db.close(); wal=self.path/'wal.ndb'; data=bytearray(wal.read_bytes()); data[-1]^=1; wal.write_bytes(data)
        with self.assertRaises(StorageError): Database(self.path)
    def test_process_exit_recovery(self):
        self.db.close()
        code="from nanodb import Database; import os; d=Database(%r); d.execute('BEGIN'); d.execute('DELETE FROM people WHERE id=1'); d.execute('COMMIT'); d.execute('BEGIN'); d.execute('DELETE FROM people'); os._exit(0)" % str(self.path)
        subprocess.run([sys.executable,'-c',code],check=True)
        self.db=Database(self.path); self.assertEqual(self.rows('SELECT id FROM people ORDER BY id'),[(2,),(3,)])
    def test_ddl_recovery(self):
        self.db.executescript('BEGIN; CREATE TABLE x (id INT); INSERT INTO x VALUES (5); CREATE INDEX ix ON x(id); DROP TABLE people; COMMIT;')
        self.db.close(); self.db=Database(self.path)
        self.assertEqual(self.rows('SHOW TABLES'),[('x',)])
        self.assertEqual(self.rows('SELECT id FROM x WHERE id=5'),[(5,)])

if __name__=='__main__': unittest.main()
