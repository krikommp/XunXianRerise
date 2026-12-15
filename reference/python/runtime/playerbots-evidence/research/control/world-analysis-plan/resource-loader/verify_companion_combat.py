"""Run career-only regression and require actual completion of companion and mount checks."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
import verify_career_combat as fixtures


REQUIRED = ('verify_qimen', 'verify_soldier_chase', 'verify_soldier_follow',
            'verify_soldier_skills', 'verify_training_summons', 'verify_qimen_support',
            'verify_soldier_orders', 'verify_buffered_orders', 'verify_ride_contacts',
            'verify_ride_sweeps')


def verify(tables, worker):
    completed = []

    def tracked(check):
        def run(*args, **kwargs):
            result = check(*args, **kwargs)
            completed.append(check.__name__)
            return result
        return run

    with ExitStack() as stack:
        for name in REQUIRED:
            stack.enter_context(patch.object(fixtures, name, tracked(getattr(fixtures, name))))
        report = fixtures.verify(tables, worker, careers_only=True)
    missing = set(REQUIRED).difference(completed)
    if missing:
        raise AssertionError(('missing companion checks', sorted(missing)))
    report['companion_checks'] = completed
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('worker', type=Path)
    args = parser.parse_args()
    mount, _ = fixtures.open_configured_world(args.archive, ('mb',), service='world')
    ids = sorted({*fixtures.STARTER_TABLES, *fixtures.TRIAL_COMBAT_TABLES, *fixtures.FIELD_TABLES,
                  32, 82, 88, 102, 211})
    with mount as resources, tempfile.TemporaryDirectory() as work:
        tables = fixtures.TableSet.load(resources, 'mb', ids)
        with fixtures.RustPositionWorker(args.worker, Path(work) / 'world.journal') as worker:
            print(json.dumps(verify(tables, worker), ensure_ascii=False))
