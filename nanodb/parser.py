"""Small, explicit SQL tokenizer and recursive-descent parser. No eval()."""
import re
from .errors import SQLError

TOKEN = re.compile(r"\s+|--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[A-Za-z_][A-Za-z_0-9]*|<=|>=|<>|!=|[(),;.*=<>+-]", re.S)

class Parser:
    def __init__(self, sql):
        self.tokens = []
        pos = 0
        while pos < len(sql):
            m = TOKEN.match(sql, pos)
            if not m:
                raise SQLError(f'Unexpected character at position {pos}: {sql[pos]!r}')
            t = m.group()
            if not (t.isspace() or t.startswith(('--', '/*'))):
                self.tokens.append(t)
            pos = m.end()
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else ''

    def take(self):
        t = self.peek()
        if not t:
            raise SQLError('Unexpected end of SQL')
        self.i += 1
        return t

    def accept(self, t):
        if self.peek().upper() == t:
            self.i += 1
            return True
        return False

    def expect(self, t):
        if not self.accept(t):
            raise SQLError(f'Expected {t}, got {self.peek() or "end of SQL"}')

    def name(self):
        t = self.take()
        if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', t):
            raise SQLError(f'Expected identifier, got {t}')
        return t.lower()

    def ref(self):
        n = self.name()
        if self.accept('.'):
            n += '.' + self.name()
        return n

    def literal(self):
        sign = -1 if self.accept('-') else 1
        if sign == 1:
            self.accept('+')
        t = self.take()
        if re.fullmatch(r'\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', t):
            return sign * (float(t) if any(c in t.lower() for c in '.e') else int(t))
        if sign == -1:
            raise SQLError('Expected number after minus')
        if t.startswith("'"):
            return t[1:-1].replace("''", "'")
        if t.upper() in ('NULL', 'TRUE', 'FALSE'):
            return {'NULL': None, 'TRUE': True, 'FALSE': False}[t.upper()]
        raise SQLError(f'Expected literal, got {t}')

    def comma_list(self, fn):
        result = [fn()]
        while self.accept(','):
            result.append(fn())
        return result

    def operand(self):
        t = self.peek()
        if t and (t[0].isdigit() or t[0] in "'+-" or t.upper() in ('NULL', 'TRUE', 'FALSE')):
            return ('lit', self.literal())
        return ('col', self.ref())

    def predicate(self):
        if self.accept('NOT'):
            return ('not', self.predicate())
        if self.accept('('):
            x = self.expr()
            self.expect(')')
            return x
        left = self.operand()
        if self.accept('IS'):
            neg = self.accept('NOT')
            self.expect('NULL')
            return ('isnotnull' if neg else 'isnull', left)
        op = self.take()
        if op not in ('=', '!=', '<>', '<', '>', '<=', '>='):
            raise SQLError(f'Expected comparison, got {op}')
        return ('cmp', op, left, self.operand())

    def conjunction(self):
        x = self.predicate()
        while self.accept('AND'):
            x = ('and', x, self.predicate())
        return x

    def expr(self):
        x = self.conjunction()
        while self.accept('OR'):
            x = ('or', x, self.conjunction())
        return x

    def where(self):
        return self.expr() if self.accept('WHERE') else None

    def column_def(self):
        n, typ = self.name(), self.take().upper()
        if typ not in ('INT', 'INTEGER', 'REAL', 'FLOAT', 'TEXT', 'BOOL', 'BOOLEAN'):
            raise SQLError(f'Unsupported type {typ}')
        col = {'name': n, 'type': {'INT':'INTEGER','FLOAT':'REAL','BOOL':'BOOLEAN'}.get(typ, typ), 'pk':False, 'notnull':False, 'unique':False}
        while True:
            if self.accept('PRIMARY'):
                self.expect('KEY'); col.update(pk=True, notnull=True, unique=True)
            elif self.accept('NOT'):
                self.expect('NULL'); col['notnull'] = True
            elif self.accept('UNIQUE'):
                col['unique'] = True
            else:
                return col

    def select_item(self):
        if self.accept('*'):
            return ('star', '*', None)
        n = self.ref()
        if self.accept('('):
            if n.upper() not in ('COUNT','SUM','AVG','MIN','MAX'):
                raise SQLError(f'Unsupported aggregate {n}')
            arg = '*' if self.accept('*') else self.ref()
            self.expect(')')
            if arg == '*' and n != 'count':
                raise SQLError('Only COUNT accepts *')
            return (n, arg, self.name() if self.accept('AS') else None)
        return ('col', n, self.name() if self.accept('AS') else None)

    def select(self):
        distinct = self.accept('DISTINCT')
        items = self.comma_list(self.select_item)
        self.expect('FROM'); table = self.name()
        joins = []
        while self.peek().upper() in ('JOIN','INNER'):
            self.accept('INNER'); self.expect('JOIN'); other = self.name(); self.expect('ON')
            joins.append((other, self.expr()))
        where = self.where()
        group = []
        if self.accept('GROUP'):
            self.expect('BY'); group = self.comma_list(self.ref)
        order = []
        if self.accept('ORDER'):
            self.expect('BY')
            def term():
                n = self.ref(); desc = self.accept('DESC')
                if not desc: self.accept('ASC')
                return n, desc
            order = self.comma_list(term)
        limit = None; offset = 0
        if self.accept('LIMIT'):
            limit = self.literal()
            if type(limit) is not int or limit < 0: raise SQLError('LIMIT must be a nonnegative integer')
        if self.accept('OFFSET'):
            offset = self.literal()
            if type(offset) is not int or offset < 0: raise SQLError('OFFSET must be a nonnegative integer')
        return dict(kind='select',table=table,items=items,joins=joins,where=where,group=group,order=order,limit=limit,offset=offset,distinct=distinct)

    def statement(self):
        cmd = self.take().upper()
        if cmd == 'CREATE':
            if self.accept('TABLE'):
                table = self.name(); self.expect('('); cols = self.comma_list(self.column_def); self.expect(')')
                return dict(kind='create_table',table=table,columns=cols)
            unique = self.accept('UNIQUE'); self.expect('INDEX'); name = self.name(); self.expect('ON'); table = self.name(); self.expect('('); col = self.name(); self.expect(')')
            return dict(kind='create_index',table=table,name=name,column=col,unique=unique)
        if cmd == 'DROP':
            if self.accept('TABLE'): return dict(kind='drop_table',table=self.name())
            self.expect('INDEX'); return dict(kind='drop_index',name=self.name())
        if cmd == 'INSERT':
            self.expect('INTO'); table = self.name(); cols = None
            if self.accept('('): cols = self.comma_list(self.name); self.expect(')')
            self.expect('VALUES')
            def row():
                self.expect('('); vals = self.comma_list(self.literal); self.expect(')'); return vals
            return dict(kind='insert',table=table,columns=cols,rows=self.comma_list(row))
        if cmd == 'SELECT': return self.select()
        if cmd == 'EXPLAIN':
            self.expect('SELECT'); return dict(kind='explain',query=self.select())
        if cmd == 'UPDATE':
            table = self.name(); self.expect('SET')
            def assign():
                c = self.name(); self.expect('='); return c,self.operand()
            return dict(kind='update',table=table,assignments=self.comma_list(assign),where=self.where())
        if cmd == 'DELETE':
            self.expect('FROM'); table = self.name(); return dict(kind='delete',table=table,where=self.where())
        if cmd in ('BEGIN','COMMIT','ROLLBACK'):
            self.accept('TRANSACTION'); return dict(kind=cmd.lower())
        if cmd == 'SHOW':
            self.expect('TABLES'); return dict(kind='show')
        if cmd in ('DESCRIBE','DESC'): return dict(kind='describe',table=self.name())
        if cmd == 'CHECKPOINT': return dict(kind='checkpoint')
        raise SQLError(f'Unsupported statement {cmd}')

    def parse(self):
        statements = []
        while self.peek():
            if self.accept(';'): continue
            statements.append(self.statement())
            if self.peek(): self.expect(';')
        return statements
