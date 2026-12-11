"""Portable interactive SQL console and script runner."""
import argparse
import sys
from pathlib import Path
from . import Database, NanoDBError, __version__


def display(result):
    if result.columns:
        rows = [[str(x) if x is not None else 'NULL' for x in row] for row in result.rows]
        widths = [max(len(c),*( [len(r[i]) for r in rows] or [0])) for i,c in enumerate(result.columns)]
        line = '+-'+'-+-'.join('-'*w for w in widths)+'-+'
        def fmt(row): return '| '+' | '.join(v.ljust(w) for v,w in zip(row,widths))+' |'
        print(line); print(fmt(result.columns)); print(line)
        for row in rows: print(fmt(row))
        print(line); print(f'{len(rows)} row(s)')
    else: print(result.message + (f' — {result.rowcount} row(s)' if result.message in ('INSERT','UPDATE','DELETE') else ''))


def complete(text):
    # Ignore semicolons inside SQL strings and comments.
    from .parser import TOKEN
    pos=0; last=''
    while pos<len(text):
        m=TOKEN.match(text,pos)
        if not m: return False if text[pos]=="'" or text[pos:pos+2]=='/*' else text.rstrip().endswith(';')
        t=m.group(); pos=m.end()
        if not (t.isspace() or t.startswith(('--','/*'))): last=t
    return last==';'


def main(argv=None):
    p=argparse.ArgumentParser(description='NanoDB — a database engine built from scratch')
    p.add_argument('database',nargs='?',default='nanodb_data',help='database directory')
    group=p.add_mutually_exclusive_group()
    group.add_argument('-e','--execute',help='execute SQL and exit')
    group.add_argument('-f','--file',type=Path,help='execute SQL file and exit')
    p.add_argument('--version',action='version',version=__version__)
    args=p.parse_args(argv)
    try:
        with Database(args.database) as db:
            if args.execute is not None or args.file is not None:
                sql=args.execute if args.execute is not None else args.file.read_text(encoding='utf-8')
                for result in db.executescript(sql): display(result)
                if db.tx is not None:
                    print('Error: uncommitted transaction rolled back on exit',file=sys.stderr); return 1
                return 0
            print(f'NanoDB {__version__} | {args.database} | .help for commands')
            buf=''
            while True:
                try: line=input('nano> ' if not buf else ' ...> ')
                except EOFError: break
                except KeyboardInterrupt: print('\nInput cleared'); buf=''; continue
                if not buf and line.strip().startswith('.'):
                    command=line.strip().lower()
                    if command in ('.quit','.exit'): break
                    if command=='.help': print('.tables  .checkpoint  .quit\nEnd SQL statements with ;\nCREATE TABLE, INSERT, SELECT, UPDATE, DELETE, EXPLAIN, BEGIN, COMMIT, ROLLBACK')
                    elif command=='.tables': display(db.execute('SHOW TABLES'))
                    elif command=='.checkpoint':
                        try: display(db.execute('CHECKPOINT'))
                        except NanoDBError as exc: print(f'Error: {exc}',file=sys.stderr)
                    else: print('Unknown command')
                    continue
                if not buf and not line.strip(): continue
                buf+=line+'\n'
                if not complete(buf): continue
                try:
                    for result in db.executescript(buf): display(result)
                except NanoDBError as exc: print(f'Error: {exc}',file=sys.stderr)
                buf=''
            if db.tx is not None: print('Uncommitted transaction rolled back.')
            return 0
    except (NanoDBError,OSError) as exc:
        print(f'Error: {exc}',file=sys.stderr); return 1
