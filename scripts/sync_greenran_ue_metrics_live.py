#!/usr/bin/env python3
"""Continuously publish the authoritative GreenRAN lake to InfluxDB."""

import argparse
import fcntl
import json
import os
import signal
import sqlite3
import time
from pathlib import Path

from sync_greenran_ue_metrics_to_influx import publish


STOP = False


def _stop(_signum, _frame):
    global STOP
    STOP = True


def _latest_timestamp(db_path):
    with sqlite3.connect(str(db_path)) as conn:
        values = []
        for table in ('decisions_history', 'energy_commands', 'ue_metrics'):
            try:
                value = conn.execute(f'SELECT MAX(timestamp) FROM {table}').fetchone()[0]
            except sqlite3.Error:
                value = None
            if value is not None:
                values.append(int(value))
        return max(values) if values else None


def _heartbeat(influx_url, fresh, age_seconds, latest_timestamp):
    now = time.time()
    fields = (
        f'fresh={1 if fresh else 0}i,'
        f'age_seconds={float(age_seconds):.6f},'
        f'latest_timestamp={int(latest_timestamp or 0)}i'
    )
    body = f'greenran_telemetry_sync {fields} {int(now * 1_000_000_000)}\n'.encode()
    import urllib.request
    from sync_greenran_ue_metrics_to_influx import _influx_write_headers
    request = urllib.request.Request(
        influx_url.rstrip('/') + '/write?db=influx&precision=ns',
        data=body,
        method='POST',
        headers=_influx_write_headers(),
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        if response.status not in (200, 204):
            raise RuntimeError(f'InfluxDB respondeu HTTP {response.status}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--influx-url', default='http://127.0.0.1:8086')
    parser.add_argument('--interval', type=float, default=5.0)
    parser.add_argument('--freshness-seconds', type=float, default=60.0)
    parser.add_argument('--checkpoint', required=True, type=Path)
    parser.add_argument('--log', type=Path)
    args = parser.parse_args()

    # Singleton: apenas uma instância por checkpoint. Instâncias extras saem
    # imediatamente em vez de competir pelo mesmo watermark.
    lock_path = args.checkpoint.with_suffix(args.checkpoint.suffix + '.lock')
    lock_handle = open(lock_path, 'w')
    try:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(
            json.dumps({'status': 'already_running', 'lock': str(lock_path)}),
            flush=True,
        )
        return
    lock_handle.write(str(os.getpid()) + '\n')
    lock_handle.flush()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log_handle = args.log.open('a', encoding='utf-8') if args.log else None

    def log(payload):
        line = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        print(line, flush=True)
        if log_handle:
            log_handle.write(line + '\n')
            log_handle.flush()

    try:
        while not STOP:
            started = time.time()
            latest = _latest_timestamp(args.db) if args.db.exists() else None
            age = (started - latest) if latest is not None else float('inf')
            fresh = latest is not None and age <= args.freshness_seconds
            try:
                result = publish(args.db, args.influx_url, checkpoint_path=args.checkpoint) if args.db.exists() else {'rows': 0, 'points': 0, 'latest_timestamp': None}
                _heartbeat(args.influx_url, fresh, age, latest)
                log({'status': 'fresh' if fresh else 'stale', 'latest_timestamp': latest, 'age_seconds': age, **result})
            except Exception as exc:  # keep the supervisor alive across transient Influx/SQLite errors
                log({'status': 'error', 'error': str(exc), 'latest_timestamp': latest, 'age_seconds': age})
            delay = max(0.1, args.interval - (time.time() - started))
            time.sleep(delay)
    finally:
        if log_handle:
            log_handle.close()


if __name__ == '__main__':
    main()
