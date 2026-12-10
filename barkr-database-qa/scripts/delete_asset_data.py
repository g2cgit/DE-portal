"""Preview selected current/legacy listings and delete only with --execute."""
import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.asset_cleanup import build_plan, execute_plan
from src.database import connect, load_config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, help='Exact name of the database configured in .env')
    parser.add_argument('--asset-type', nargs='+', required=True, type=str.lower,
                        choices=['artwork','watch','jewelry','card','jet','memorabilia','car','gpu'])
    parser.add_argument('--execute', action='store_true', help='Delete the previewed records in one transaction')
    args = parser.parse_args()
    config = load_config(PROJECT_ROOT)
    if config.dbname != args.database:
        parser.error(f'Configured database is {config.dbname!r}, not {args.database!r}.')
    selected = tuple(dict.fromkeys(args.asset_type))
    conn = connect(config)
    try:
        conn.set_session(readonly=not args.execute, isolation_level='SERIALIZABLE' if args.execute else 'REPEATABLE READ')
        with conn.cursor() as cur:
            cur.execute('SELECT current_database()')
            if cur.fetchone()[0] != args.database:
                raise RuntimeError('Connected database does not match --database')
            plan = build_plan(cur, selected)
            print(f'Database: {args.database}')
            print('Selected asset types: ' + ', '.join(selected))
            for table, count in plan.counts.items():
                if count:
                    print(f'  {table}: {count}')
            print(f'Total rows selected: {sum(plan.counts.values())}')
            if not args.execute:
                print('Preview only: no data changed. Add --execute to delete these rows.')
                conn.rollback()
                return 0
            deleted = execute_plan(cur, plan)
        conn.commit()
        print(f'Deleted {sum(deleted.values())} rows. Shared lookup rows and table definitions retained.')
        return 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == '__main__':
    raise SystemExit(main())
