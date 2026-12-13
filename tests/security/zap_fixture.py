import json
from pathlib import Path

CONTRACT = json.loads((Path(__file__).resolve().parents[2] / ".github/zap/contract.json").read_text())

def clean_zap():
    return {'@version': '2.17.1', 'site': [{'@name': 'http://api:8080', '@host': 'api',
            '@port': '8080', '@ssl': 'false', 'alerts': []}]}


def completion(**identity):
    return {**identity, 'target': 'http://api:8080', 'cleanup_completed': True,
            'operations': len(CONTRACT['operations']), 'operation_contract': CONTRACT['operations'], 'plan_elapsed_seconds': 700, 'seed_completed': True, 'passive_remaining': 0,
            'plan': {'started': '2026-12-13T20:00:00Z', 'finished': '2026-12-13T20:01:00Z',
                     'error': [], 'warn': []}, 'active_scans': [{'progress': '100', 'state': 'FINISHED'}],
            'statistics': {'openapi.urls.added': len(CONTRACT['operations']), 'stats.ascan.time': 590000, 'stats.ascan.urls': 100,
                           'stats.auto.job.passiveScan-config.run': 1, 'stats.auto.job.openapi.run': 1,
                           'stats.auto.job.passiveScan-wait.run': 2, 'stats.auto.job.activeScan.run': 1,
                           'stats.auto.job.report.run': 1}}
