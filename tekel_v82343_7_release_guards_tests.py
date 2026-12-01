"""Interrupted-update startup and backup isolation regressions; no live I/O."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

import tekel_release_packager
from tekel_validation_sandbox import copy_release

ROOT = Path(__file__).resolve().parent


def _environment() -> dict[str, str]:
    result = {k: v for k, v in os.environ.items() if not k.startswith(('BINANCE_', 'BOTAFIN_'))}
    result.update({'BINANCE_TRADING_ENABLED': '0', 'BOTAFIN_LIVE_CONFIRMATION': '',
                   'BINANCE_API_KEY': '', 'BINANCE_API_SECRET': '', 'BOTAFIN_TEST_RUNTIME': '1',
                   'PYTHONDONTWRITEBYTECODE': '1'})
    return result


def test_direct_app_start_refuses_interrupted_update_before_runtime():
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp)
        for source in ROOT.glob('*.py'):
            shutil.copy2(source, target / source.name)
        (target / '.tekel_update_pending.json').write_text('{}')
        result = subprocess.run([sys.executable, str(target / 'app.py')], cwd=target,
                                env=_environment(), capture_output=True, text=True, timeout=30)
        assert result.returncode != 0
        assert 'Actualizare TEKEL întreruptă' in result.stdout + result.stderr
        assert not (target / 'logs').exists()


def test_mac_launchers_refuse_pending_update_without_setup_or_env():
    for name in ['start_live_mac.sh', 'run_mac.sh']:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            shutil.copy2(ROOT / name, target / name)
            (target / '.tekel_update_pending.json').write_text('{}')
            result = subprocess.run(['bash', str(target / name), '--check-only'], cwd=target,
                                    env=_environment(), capture_output=True, text=True, timeout=10)
            assert result.returncode == 2
            assert 'actualizare TEKEL întreruptă' in result.stderr
            assert not (target / '.venv').exists()
            assert not (target / '.env').exists()


def test_compile_gate_ignores_retained_old_code_backups():
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp)
        shutil.copy2(ROOT / 'tekel_compile_check.py', target / 'tekel_compile_check.py')
        backup = target / '.tekel_update_backups' / 'old'
        backup.mkdir(parents=True)
        (backup / 'old.py').write_text('this is deliberately not valid python @@@')
        result = subprocess.run([sys.executable, str(target / 'tekel_compile_check.py')], cwd=target,
                                env=_environment(), capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "'compiled_python_files': 1" in result.stdout


def test_packaging_omits_backups_and_refuses_pending_update():
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp) / 'source'
        target.mkdir()
        (target / '.env').write_text('BINANCE_API_KEY=\nBINANCE_API_SECRET=\n')
        (target / 'app.py').write_text('APP_VERSION = "TEKEL_TEST"\n')
        backup = target / '.tekel_update_backups' / 'old'
        backup.mkdir(parents=True)
        (backup / 'old.py').write_text('old backup')
        output = Path(temp) / 'release.zip'
        with patch.object(tekel_release_packager, 'ROOT', target):
            tekel_release_packager.build(output)
            with zipfile.ZipFile(output) as archive:
                assert not any('.tekel_update_backups' in name for name in archive.namelist())
            (target / '.tekel_update_pending.json').write_text('{}')
            try:
                tekel_release_packager.build(output)
            except RuntimeError as exc:
                assert 'forbidden runtime artifact' in str(exc)
            else:
                raise AssertionError('Pending-update package was accepted')


def test_validation_copy_does_not_treat_backups_as_current_code():
    with tempfile.TemporaryDirectory() as temp:
        source, destination = Path(temp) / 'source', Path(temp) / 'destination'
        source.mkdir()
        shutil.copy2(ROOT / '.env.example', source / '.env.example')
        (source / 'app.py').write_text('APP_VERSION = "TEKEL_TEST"\n')
        backup = source / '.tekel_update_backups' / 'old'
        backup.mkdir(parents=True)
        (backup / 'old.py').write_text('old backup')
        copy_release(source, destination)
        assert (destination / 'app.py').exists()
        assert not (destination / '.tekel_update_backups').exists()
