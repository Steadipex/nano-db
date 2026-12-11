"""NanoDB's relational execution engine, independent of other databases."""
from dataclasses import dataclass, field
import math
import operator
from .btree import BPlusTree
from .errors import SQLError, ConstraintError, StorageError
from .parser import Parser
from .storage import Storage

@dataclass
class Result:
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    rowcount: int = 0
    message: str = ''

    def dicts(self):
        return [dict(zip(self.columns, row)) for row in self.rows]

class Table:
    def __init__(self, columns, rows=None, next_id=1, specs=None):
        self.columns = columns
        self.names = [c['name'] for c in columns]
        self.rows = rows if rows is not None else {}
        self.next_id = next_id
        self.specs = specs if specs is not None else {}
        self.indexes = {}
        self.rebuild()

    def rebuild(self):
        self.indexes = {name:BPlusTree() for name in self.specs}
        for name,spec in self.specs.items():
            pos = self.names.index(spec['column']); tree = self.indexes[name]
            for rid, row in self.rows.items():
                val = row[pos]
                if spec['unique'] and val is not None and tree.get(val):
                    raise ConstraintError(f'UNIQUE constraint failed: {spec["column"]}')
                tree.insert(val, rid)

    def clone(self):
        return Table(self.columns, self.rows.copy(), self.next_id, self.specs.copy())

    def dump(self):
        return {'columns':self.columns,'rows':[[rid,list(row)] for rid,row in self.rows.items()], 'next_id':self.next_id,'specs':self.specs}

    @classmethod
    def load(cls, obj):
        return cls(obj['columns'], {rid:tuple(row) for rid,row in obj['rows']}, obj['next_id'], obj['specs'])

    def normalize(self, vals):
        result = []
        for c,v in zip(self.columns,vals):
            if v is None:
                if c['notnull']: raise ConstraintError(f'NOT NULL constraint failed: {c["name"]}')
            elif c['type'] == 'INTEGER' and type(v) is int: pass
            elif c['type'] == 'REAL' and type(v) in (int,float):
                try: v = float(v)
                except OverflowError: raise ConstraintError(f'Value too large: {c["name"]}') from None
                if not math.isfinite(v): raise ConstraintError('Non-finite REAL is not supported')
            elif c['type'] == 'TEXT' and type(v) is str: pass
            elif c['type'] == 'BOOLEAN' and type(v) is bool: pass
            else: raise ConstraintError(f'Expected {c["type"]} for {c["name"]}, got {type(v).__name__}')
            result.append(v)
        return tuple(result)

    def apply_rows(self, removed, upserted, next_id):
        for rid in removed: self.rows.pop(rid, None)
        for rid,row in upserted: self.rows[rid] = tuple(row)
        self.next_id = next_id
        self.rebuild()


def resolve(ref, schema):
    if '.' in ref:
        if ref not in schema: raise SQLError(f'Unknown column {ref}')
        return ref
    matches = [k for k in schema if k.rsplit('.',1)[-1] == ref]
    if len(matches) != 1: raise SQLError(f'{"Ambiguous" if matches else "Unknown"} column {ref}')
    return matches[0]


def bind_operand(op, schema):
    return ('col',resolve(op[1],schema)) if op[0] == 'col' else op


def bind_expr(expr,schema):
    if expr is None: return None
    k = expr[0]
    if k == 'cmp': return (k,expr[1],bind_operand(expr[2],schema),bind_operand(expr[3],schema))
    if k in ('and','or'): return (k,bind_expr(expr[1],schema),bind_expr(expr[2],schema))
    if k == 'not': return (k,bind_expr(expr[1],schema))
    return (k,bind_operand(expr[1],schema))


def value(op,row):
    return row[op[1]] if op[0] == 'col' else op[1]

OPS = {'=':operator.eq,'!=':operator.ne,'<>':operator.ne,'<':operator.lt,'>':operator.gt,'<=':operator.le,'>=':operator.ge}


def comparable(a,b):
    return type(a) is type(b) or (type(a) in (int,float) and type(b) in (int,float))


def evaluate(expr,row):
    if expr is None: return True
    k = expr[0]
    if k == 'cmp':
        a,b = value(expr[2],row),value(expr[3],row)
        if a is None or b is None: return None
        if not comparable(a,b):
            if expr[1] in ('=','!=','<>'): return expr[1] != '='
            raise SQLError('Cannot order values of different types')
        return OPS[expr[1]](a,b)
    if k == 'isnull': return value(expr[1],row) is None
    if k == 'isnotnull': return value(expr[1],row) is not None
    if k == 'not':
        x = evaluate(expr[1],row); return None if x is None else not x
    a,b = evaluate(expr[1],row),evaluate(expr[2],row)
    if k == 'and':
        if a is False or b is False: return False
        return None if a is None or b is None else True
    if a is True or b is True: return True
    return None if a is None or b is None else False


class Database:
    """Single connection, exclusive process lock, explicit or automatic transactions."""
    def __init__(self, path='nanodb_data'):
        self.storage = Storage(path)
        self.tx = None; self.pending = []; self.closed = False
        try:
            state, records = self.storage.load()
            self.tables = {n:Table.load(t) for n,t in state['tables'].items()}
            self.seq = state['seq']
            for record in records:
                for op in record['ops']: self._apply(self.tables,op)
                self.seq = record['seq']
        except BaseException:
            self.storage.close(); raise

    @staticmethod
    def _apply(tables, op):
        n = op['table']; k = op['kind']
        if k == 'replace': tables[n] = Table.load(op['data'])
        elif k == 'drop': del tables[n]
        elif k == 'rows': tables[n].apply_rows(op['removed'],op['upserted'],op['next_id'])
        else: raise StorageError(f'Unknown WAL operation {k}')

    def __enter__(self): return self
    def __exit__(self,*args): self.close()

    def close(self):
        if not self.closed:
            self.tx = None; self.pending = []; self.storage.close(); self.closed = True

    def _ensure_open(self):
        if self.closed: raise StorageError('Database is closed')
        if self.storage.poisoned: raise StorageError('Reopen database after a storage failure')

    @property
    def active(self): return self.tx if self.tx is not None else self.tables

    def _commit(self, tables, ops):
        if ops:
            self.storage.append(self.seq + 1,ops)
            self.seq += 1
        self.tables = tables

    def execute(self,sql):
        self._ensure_open()
        stmts = Parser(sql).parse()
        if len(stmts) != 1: raise SQLError('execute() expects one statement; use executescript()')
        return self._execute(stmts[0])

    def executescript(self,sql):
        self._ensure_open()
        return [self._execute(s) for s in Parser(sql).parse()]

    def checkpoint(self):
        self._ensure_open()
        if self.tx is not None: raise SQLError('Cannot checkpoint during a transaction')
        self.storage.checkpoint(self.seq,{n:t.dump() for n,t in self.tables.items()})

    @staticmethod
    def _table(tables,n):
        if n not in tables: raise SQLError(f'Unknown table {n}')
        return tables[n]

    @staticmethod
    def _index_owner(tables,name):
        for n,t in tables.items():
            if name in t.specs: return n
        return None

    def _execute(self,s):
        k = s['kind']
        if k == 'begin':
            if self.tx is not None: raise SQLError('Transaction already active')
            self.tx = self.tables.copy(); self.pending = []; return Result(message='BEGIN')
        if k in ('commit','rollback'):
            if self.tx is None: raise SQLError('No active transaction')
            if k == 'commit': self._commit(self.tx,self.pending)
            self.tx = None; self.pending = []; return Result(message=k.upper())
        if k == 'checkpoint': self.checkpoint(); return Result(message='CHECKPOINT')
        if k == 'show': return Result(['table'],[(n,) for n in sorted(self.active)])
        if k == 'describe':
            t = self._table(self.active,s['table'])
            return Result(['column','type','primary_key','not_null','unique'],[(c['name'],c['type'],c['pk'],c['notnull'],c['unique']) for c in t.columns])
        if k in ('select','explain'): return self._select(s if k == 'select' else s['query'], k == 'explain')
        tables = self.active.copy()
        result,ops = self._mutate(tables,s)
        if self.tx is not None:
            self.tx = tables; self.pending.extend(ops)
        else: self._commit(tables,ops)
        return result

    def _mutate(self,tables,s):
        k = s['kind']; n = s.get('table')
        if k == 'create_table':
            if n in tables: raise SQLError(f'Table already exists: {n}')
            cols = s['columns']; names = [c['name'] for c in cols]
            if len(set(names)) != len(names): raise SQLError('Duplicate column')
            if sum(c['pk'] for c in cols)>1: raise SQLError('Only one primary-key column supported')
            specs = {f'__{n}_{c["name"]}_unique':{'column':c['name'],'unique':True,'implicit':True} for c in cols if c['unique']}
            if any(self._index_owner(tables,idx) is not None for idx in specs): raise SQLError('Generated index name collision')
            t = Table(cols,specs=specs); tables[n] = t
            return Result(message='CREATE TABLE'),[dict(kind='replace',table=n,data=t.dump())]
        if k == 'drop_table':
            self._table(tables,n); del tables[n]
            return Result(message='DROP TABLE'),[dict(kind='drop',table=n)]
        if k == 'drop_index':
            n = self._index_owner(tables,s['name'])
            if n is None: raise SQLError('Unknown index')
        t = self._table(tables,n).clone()
        tables[n] = t
        if k == 'create_index':
            if s['name'].startswith('__'): raise SQLError('Index names beginning with __ are reserved')
            if self._index_owner(tables,s['name']) is not None: raise SQLError('Index already exists')
            if s['column'] not in t.names: raise SQLError('Unknown column')
            t.specs[s['name']] = dict(column=s['column'],unique=s['unique'],implicit=False); t.rebuild()
            return Result(message='CREATE INDEX'),[dict(kind='replace',table=n,data=t.dump())]
        if k == 'drop_index':
            if t.specs[s['name']]['implicit']: raise SQLError('Cannot drop a constraint index')
            del t.specs[s['name']]; t.rebuild()
            return Result(message='DROP INDEX'),[dict(kind='replace',table=n,data=t.dump())]
        removed=[]; upserted=[]; next_id=t.next_id
        if k == 'insert':
            cols = s['columns'] if s['columns'] is not None else t.names
            if len(set(cols)) != len(cols) or any(c not in t.names for c in cols): raise SQLError('Invalid INSERT column list')
            for row in s['rows']:
                if len(row) != len(cols): raise SQLError('INSERT value count mismatch')
                data = dict(zip(cols,row)); vals = t.normalize([data.get(c) for c in t.names]); upserted.append((next_id,vals)); next_id += 1
        else:
            schema = [n+'.'+c for c in t.names]; where = bind_expr(s['where'],schema)
            assignments = []
            if k == 'update':
                for col,op in s['assignments']:
                    if col not in t.names: raise SQLError(f'Unknown column {col}')
                    assignments.append((t.names.index(col),bind_operand(op,schema)))
                if len({p for p,_ in assignments}) != len(assignments): raise SQLError('Duplicate SET column')
            ids,_ = self._candidates(t,where)
            for rid in sorted(ids if ids is not None else t.rows):
                row = t.rows[rid]; ctx = dict(zip(schema,row))
                if evaluate(where,ctx) is not True: continue
                if k == 'delete': removed.append(rid)
                else:
                    vals = list(row)
                    for pos,op in assignments: vals[pos] = value(op,ctx)
                    upserted.append((rid,t.normalize(vals)))
        count = len(removed)+len(upserted)
        if not count: return Result(rowcount=0,message=k.upper()),[]
        t.apply_rows(removed,upserted,next_id)
        return Result(rowcount=count,message=k.upper()),[dict(kind='rows',table=n,removed=removed,upserted=upserted,next_id=next_id)]

    @staticmethod
    def _candidates(t,expr):
        if expr is None: return None,'TABLE SCAN'
        if expr[0] in ('and','or'):
            a,pa=Database._candidates(t,expr[1]); b,pb=Database._candidates(t,expr[2])
            if expr[0]=='and':
                if a is None: return b,pb
                if b is None: return a,pa
                return a&b, f'INTERSECT ({pa}; {pb})'
            if a is not None and b is not None: return a|b,f'UNION ({pa}; {pb})'
            return None,'TABLE SCAN'
        if expr[0] != 'cmp': return None,'TABLE SCAN'
        _,op,left,right = expr
        if left[0]=='lit' and right[0]=='col':
            left,right=right,left; op={'<':'>','>':'<','<=':'>=','>=':'<='}.get(op,op)
        if left[0]!='col' or right[0]!='lit' or op not in ('=','<','>','<=','>='): return None,'TABLE SCAN'
        col=left[1].rsplit('.',1)[-1]; val=right[1]
        for name,spec in t.specs.items():
            if spec['column'] != col: continue
            typ=t.columns[t.names.index(col)]['type']
            compatible=type(val) in {'INTEGER':(int,float),'REAL':(int,float),'TEXT':(str,),'BOOLEAN':(bool,)}[typ]
            if val is None: return set(),f'INDEX {name} (NULL comparison)'
            if not compatible: continue
            tree=t.indexes[name]
            ids=tree.get(val) if op=='=' else tree.range(high=val,include_high=op=='<=') if op in ('<','<=') else tree.range(low=val,include_low=op=='>=')
            return ids,f'INDEX {name} ({col} {op} literal)'
        return None,'TABLE SCAN'

    def _select(self,s,explain):
        n=s['table']; t=self._table(self.active,n); schema=[n+'.'+c for c in t.names]
        joins=[]; seen={n}
        for other,expr in s['joins']:
            if other in seen: raise SQLError('Self-joins and aliases are not supported')
            seen.add(other); ot=self._table(self.active,other); cols=[other+'.'+c for c in ot.names]; schema+=cols
            joins.append((ot,cols,bind_expr(expr,schema),other))
        where=bind_expr(s['where'],schema)
        ids,plan=self._candidates(t,where) if not joins else (None,'TABLE SCAN')
        items=[]
        for kind,arg,alias in s['items']:
            if kind=='star': items.extend(('col',c,c if joins else c.split('.')[-1]) for c in schema)
            else:
                bound=resolve(arg,schema) if arg!='*' else '*'; items.append((kind,bound,alias or (arg if kind=='col' else f'{kind.upper()}({arg})')))
        headers=[x[2] for x in items]; group=[resolve(c,schema) for c in s['group']]
        agg=any(k!='col' for k,_,_ in items)
        grouped=agg or bool(group)
        if grouped and any(k=='col' and arg not in group for k,arg,_ in items): raise SQLError('Non-aggregate columns must appear in GROUP BY')
        order=[]
        for name,desc in s['order']:
            if name in headers: order.append(('output',headers.index(name),desc))
            else:
                bound=resolve(name,schema)
                if grouped and bound not in group: raise SQLError('ORDER BY column must be grouped or selected by alias')
                if s['distinct']: raise SQLError('DISTINCT requires ORDER BY to be a selected column or alias')
                order.append(('source',bound,desc))
        if explain:
            steps=[(plan,len(ids) if ids is not None else len(t.rows))]
            steps += [(f'NESTED LOOP INNER JOIN {other}',len(ot.rows)) for ot,_,_,other in joins]
            if where: steps.append(('FILTER (WHERE)',None))
            if grouped: steps.append(('HASH GROUP / AGGREGATE',None))
            if s['distinct']: steps.append(('DISTINCT',None))
            if order: steps.append(('SORT',None))
            if s['limit'] is not None or s['offset']: steps.append(('LIMIT / OFFSET',None))
            return Result(['operation','candidate_rows'],steps)
        contexts=[dict(zip(schema[:len(t.names)],t.rows[rid])) for rid in sorted(ids if ids is not None else t.rows)]
        for ot,cols,pred,_ in joins:
            contexts=[merged for ctx in contexts for row in ot.rows.values() if evaluate(pred,merged:={**ctx,**dict(zip(cols,row))}) is True]
        contexts=[r for r in contexts if evaluate(where,r) is True]
        pairs=[]
        if grouped:
            groups={}
            if not group: groups[()]=[]
            for ctx in contexts: groups.setdefault(tuple(ctx[c] for c in group),[]).append(ctx)
            for members in groups.values():
                ctx=members[0] if members else {}; vals=[]
                for k,arg,_ in items:
                    if k=='col': vals.append(ctx[arg]); continue
                    seq=[r[arg] for r in members if r[arg] is not None] if arg!='*' else members
                    if k=='count': v=len(seq)
                    elif not seq: v=None
                    elif k in ('sum','avg'):
                        if any(type(x) not in (int,float) for x in seq): raise SQLError(f'{k.upper()} requires numeric values')
                        v=sum(seq) if k=='sum' else sum(seq)/len(seq)
                    else: v=min(seq) if k=='min' else max(seq)
                    vals.append(v)
                pairs.append((tuple(vals),ctx))
        else: pairs=[(tuple(ctx[arg] for _,arg,_ in items),ctx) for ctx in contexts]
        if s['distinct']:
            seen=set(); pairs=[p for p in pairs if not (p[0] in seen or seen.add(p[0]))]
        for source,key,desc in reversed(order):
            def sort_key(p):
                v=p[0][key] if source=='output' else p[1][key]
                return (v is None,v)
            pairs.sort(key=sort_key,reverse=desc)
        start=s['offset']; end=None if s['limit'] is None else start+s['limit']
        rows=[p[0] for p in pairs[start:end]]
        return Result(headers,rows,len(rows))
