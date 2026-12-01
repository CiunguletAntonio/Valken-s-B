"""Offline installer contracts on disposable projects, never the live directory."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import stat
import tempfile
from typing import Iterator
from unittest.mock import patch

import tekel_update_installer as installer


@contextmanager
def fixture() -> Iterator[tuple[Path, Path]]:
    with tempfile.TemporaryDirectory(prefix="tekel_update_contract_") as temp:
        root = Path(temp).resolve()
        source, target = root / "release", root / "existing"
        source.mkdir()
        target.mkdir()
        old = {'app.py': 'APP_VERSION = "TEKEL_OLD"\n', 'tekel_runtime_config.py': 'VALUE = 1\n',
               'start_live_mac.sh': '#!/bin/bash\nexit 0\n'}
        new = {'app.py': 'APP_VERSION = "TEKEL_NEW"\n', 'tekel_runtime_config.py': 'VALUE = 2\n',
               'start_live_mac.sh': '#!/bin/bash\nexit 0\n', 'static/new.js': 'new_code();\n'}
        for name, text in old.items():
            (target / name).write_text(text)
        (target / 'app.py').chmod(0o640)
        (target / '.env').write_text('PRIVATE_TEST_SENTINEL=keep exactly\n')
        (target / '.env').chmod(0o600)
        (target / 'logs/research').mkdir(parents=True)
        (target / 'logs/botafin_state.json').write_text('{"position":"must survive"}\n')
        (target / 'logs/research/journal.jsonl').write_text('{"history":1}\n')
        (target / 'logs/tekel_runtime_instance.lock').write_text('{"pid":999999999999}\n')
        (target / '.venv').mkdir()
        (target / '.venv/sentinel').write_bytes(b'installed dependencies')
        manifest = []
        for name, text in new.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            mode = 0o755 if name.endswith('.sh') else 0o644
            path.chmod(mode)
            manifest.append({'path': name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'mode': mode})
        (source / installer.MANIFEST_NAME).write_text(json.dumps({'release_version': 'TEKEL_NEW', 'payload_files': manifest}))
        yield source, target


def preserved(target: Path) -> dict[str, tuple[bytes, int]]:
    result = {}
    for path in [target / '.env', *list((target / 'logs').rglob('*')), *list((target / '.venv').rglob('*'))]:
        if path.is_file():
            result[path.relative_to(target).as_posix()] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return result


def expect_error(call, fragment: str) -> None:
    try:
        call()
    except installer.UpdateError as exc:
        assert fragment in str(exc), (fragment, str(exc))
    else:
        raise AssertionError('Expected UpdateError')


def rewrite_manifest(source: Path, edit) -> None:
    path = source / installer.MANIFEST_NAME
    data = json.loads(path.read_text())
    edit(data)
    path.write_text(json.dumps(data))


def test_install_preserves_env_runtime_venv_and_payload_modes() -> None:
    with fixture() as (source, target):
        before = preserved(target)
        result = installer.install_update(source, target)
        assert result['status'] == 'INSTALLED'
        assert (target / 'app.py').read_bytes() == (source / 'app.py').read_bytes()
        assert (target / 'static/new.js').read_bytes() == (source / 'static/new.js').read_bytes()
        assert stat.S_IMODE((target / 'start_live_mac.sh').stat().st_mode) == 0o755
        assert preserved(target) == before
        backup = Path(result['backup'])
        assert (backup / 'files/app.py').read_text() == 'APP_VERSION = "TEKEL_OLD"\n'
        assert not (backup / 'files/.env').exists()


def test_stale_pid_metadata_is_not_an_active_lock() -> None:
    with fixture() as (source, target):
        assert installer.check_update(source, target)['status'] == 'CHECK_OK'
        assert installer.install_update(source, target)['status'] == 'INSTALLED'


def test_active_project_lock_blocks_without_state_changes() -> None:
    with fixture() as (source, target):
        before = preserved(target)
        with (target / 'logs/tekel_runtime_instance.lock').open('rb') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            expect_error(lambda: installer.install_update(source, target), 'Oprește-l')
            expect_error(lambda: installer.check_update(source, target), 'Oprește-l')
        assert preserved(target) == before
        assert not (target / '.tekel_update_backups').exists()


def test_check_only_never_creates_missing_lock_or_backup() -> None:
    with fixture() as (source, target):
        (target / 'logs/tekel_runtime_instance.lock').unlink()
        before = preserved(target)
        # Four code files plus the verified manifest, now retained on target so
        # subsequent validation/provenance does not depend on the unpacked ZIP.
        assert installer.check_update(source, target)['payload_files'] == 5
        assert preserved(target) == before
        assert not (target / 'logs/tekel_runtime_instance.lock').exists()
        assert not (target / '.tekel_update_backups').exists()


def test_corrupt_payload_fails_before_mutation() -> None:
    with fixture() as (source, target):
        before = preserved(target)
        (source / 'app.py').write_text('tampered\n')
        expect_error(lambda: installer.install_update(source, target), 'Checksum invalid')
        assert preserved(target) == before
        assert (target / 'app.py').read_text() == 'APP_VERSION = "TEKEL_OLD"\n'
        assert not (target / '.tekel_update_backups').exists()


def test_payload_may_not_replace_env_logs_venv_or_escape_root() -> None:
    for name in ['.env', '.ENV', 'logs/botafin_state.json', 'LOGS/botafin_state.json', '.venv/sentinel', '.VENV/sentinel', '../outside.py', '/absolute.py', 'a/../app.py']:
        with fixture() as (source, target):
            rewrite_manifest(source, lambda data: data['payload_files'].append({'path': name, 'sha256': '0' * 64, 'mode': 0o644}))
            before = preserved(target)
            expect_error(lambda: installer.install_update(source, target), 'manifest' if '..' in name or name.startswith('/') else 'protejat')
            assert preserved(target) == before


def test_duplicate_payload_is_rejected() -> None:
    with fixture() as (source, target):
        rewrite_manifest(source, lambda data: data['payload_files'].append(data['payload_files'][0]))
        expect_error(lambda: installer.install_update(source, target), 'duplicat')


def test_symlink_payload_cannot_read_external_source() -> None:
    with fixture() as (source, target):
        outside = source.parent / 'outside.js'
        outside.write_text('new_code();\n')
        (source / 'static/new.js').unlink()
        (source / 'static/new.js').symlink_to(outside)
        expect_error(lambda: installer.install_update(source, target), 'symlink')
        assert not (target / '.tekel_update_backups').exists()


def test_symlink_destination_cannot_write_outside_project() -> None:
    with fixture() as (source, target):
        outside = source.parent / 'outside'
        outside.mkdir()
        (target / 'static').symlink_to(outside, target_is_directory=True)
        expect_error(lambda: installer.install_update(source, target), 'symlink')
        assert list(outside.iterdir()) == []


def test_symlink_runtime_or_backup_directory_is_rejected() -> None:
    with fixture() as (source, target):
        (target / '.tekel_update_backups').symlink_to(source, target_is_directory=True)
        expect_error(lambda: installer.install_update(source, target), 'backup')
    with fixture() as (source, target):
        actual_logs = target / 'real_logs'
        (target / 'logs').rename(actual_logs)
        (target / 'logs').symlink_to(actual_logs, target_is_directory=True)
        expect_error(lambda: installer.install_update(source, target), 'logs')


def test_same_directory_and_non_tekel_target_are_rejected() -> None:
    with fixture() as (source, target):
        expect_error(lambda: installer.install_update(source, source), 'diferite')
        (target / 'app.py').write_text('APP_VERSION = "OTHER_APPLICATION"\n')
        expect_error(lambda: installer.install_update(source, target), 'TEKEL')


def test_invalid_source_syntax_is_rejected_before_install() -> None:
    with fixture() as (source, target):
        (source / 'app.py').write_text('def invalid(\n')
        rewrite_manifest(source, lambda data: data['payload_files'][0].update(sha256=hashlib.sha256((source / 'app.py').read_bytes()).hexdigest()))
        expect_error(lambda: installer.install_update(source, target), 'Sintaxă')
        assert not (target / '.tekel_update_backups').exists()


def test_failed_install_restores_old_code_and_does_not_leave_new_files() -> None:
    with fixture() as (source, target):
        before = preserved(target)
        original_write = installer._atomic_write
        failed = [False]

        def fail_once(path, data, mode):
            if path == target / 'tekel_runtime_config.py' and not failed[0]:
                failed[0] = True
                raise OSError('synthetic write failure')
            return original_write(path, data, mode)

        with patch.object(installer, '_atomic_write', side_effect=fail_once):
            expect_error(lambda: installer.install_update(source, target), 'restaurat')
        assert (target / 'app.py').read_text() == 'APP_VERSION = "TEKEL_OLD"\n'
        assert stat.S_IMODE((target / 'app.py').stat().st_mode) == 0o640
        assert not (target / 'static/new.js').exists()
        assert preserved(target) == before
        backup_manifest = next((target / '.tekel_update_backups').glob('*/backup_manifest.json'))
        assert json.loads(backup_manifest.read_text())['status'] == 'AUTO_ROLLED_BACK'


def test_successful_update_can_be_rolled_back_without_resetting_runtime() -> None:
    with fixture() as (source, target):
        before = preserved(target)
        installed = installer.install_update(source, target)
        result = installer.rollback_update(target, Path(installed['backup']))
        assert result['status'] == 'ROLLED_BACK'
        assert (target / 'app.py').read_text() == 'APP_VERSION = "TEKEL_OLD"\n'
        assert not (target / 'static/new.js').exists()
        assert preserved(target) == before


def test_rollback_rejects_corrupt_backup_without_changing_code() -> None:
    with fixture() as (source, target):
        installed = installer.install_update(source, target)
        backup = Path(installed['backup'])
        (backup / 'files/app.py').write_text('corrupt')
        expect_error(lambda: installer.rollback_update(target, backup), 'corupt')
        assert (target / 'app.py').read_bytes() == (source / 'app.py').read_bytes()


def test_rollback_preserves_manual_code_edits_instead_of_overwriting() -> None:
    with fixture() as (source, target):
        installed = installer.install_update(source, target)
        (target / 'app.py').write_text('APP_VERSION = "TEKEL_MANUALLY_EDITED"\n')
        expect_error(lambda: installer.rollback_update(target, Path(installed['backup'])), 's-a schimbat')
        assert (target / 'app.py').read_text() == 'APP_VERSION = "TEKEL_MANUALLY_EDITED"\n'
        assert not (target / installer.PENDING_NAME).exists()


def test_project_lock_is_held_throughout_payload_replacement() -> None:
    with fixture() as (source, target):
        original_write = installer._atomic_write
        checks = []

        def inspect_lock(path, data, mode):
            with (target / 'logs/tekel_runtime_instance.lock').open('rb') as handle:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    checks.append(True)
                else:
                    raise AssertionError('Installer did not retain project lock')
            return original_write(path, data, mode)

        with patch.object(installer, '_atomic_write', side_effect=inspect_lock):
            installer.install_update(source, target)
        # The pending marker is written under the lock, followed by the four
        # code files and the verified manifest retained on the target.
        assert checks == [True] * 6


def test_pending_update_blocks_another_install_and_check() -> None:
    with fixture() as (source, target):
        (target / installer.PENDING_NAME).write_text('{"backup":"prior interrupted update"}')
        expect_error(lambda: installer.check_update(source, target), 'întreruptă')
        expect_error(lambda: installer.install_update(source, target), 'întreruptă')
        assert not (target / '.tekel_update_backups').exists()


def test_prepared_backup_can_recover_an_interrupted_update() -> None:
    with fixture() as (source, target):
        before = preserved(target)
        result = installer.install_update(source, target)
        backup = Path(result['backup'])
        record_file = backup / 'backup_manifest.json'
        record = json.loads(record_file.read_text())
        record['status'] = 'PREPARED'
        record_file.write_text(json.dumps(record))
        (target / installer.PENDING_NAME).write_text(json.dumps({'backup': str(backup)}))
        installer.rollback_update(target, backup)
        assert not (target / installer.PENDING_NAME).exists()
        assert (target / 'app.py').read_text() == 'APP_VERSION = "TEKEL_OLD"\n'
        assert preserved(target) == before


def test_failed_automatic_restore_keeps_pending_marker_for_manual_recovery() -> None:
    with fixture() as (source, target):
        before = preserved(target)
        original_write = installer._atomic_write

        def fail_configuration_write(path, data, mode):
            if path == target / 'tekel_runtime_config.py':
                raise OSError('synthetic persistent write failure')
            return original_write(path, data, mode)

        with patch.object(installer, '_atomic_write', side_effect=fail_configuration_write):
            expect_error(lambda: installer.install_update(source, target), 'nu porni')
        marker = target / installer.PENDING_NAME
        assert marker.exists()
        backup = Path(json.loads(marker.read_text())['backup'])
        installer.rollback_update(target, backup)
        assert not marker.exists()
        assert preserved(target) == before


def test_interrupted_manual_rollback_is_guarded_and_resumable() -> None:
    with fixture() as (source, target):
        before = preserved(target)
        installed = installer.install_update(source, target)
        backup = Path(installed['backup'])
        original_write = installer._atomic_write

        def interrupt_runtime_restore(path, data, mode):
            if path == target / 'tekel_runtime_config.py':
                raise OSError('synthetic rollback interruption')
            return original_write(path, data, mode)

        try:
            with patch.object(installer, '_atomic_write', side_effect=interrupt_runtime_restore):
                installer.rollback_update(target, backup)
        except OSError:
            pass
        else:
            raise AssertionError('Rollback interruption not injected')
        assert (target / installer.PENDING_NAME).exists()
        assert (target / 'app.py').read_bytes() == (source / 'app.py').read_bytes()
        assert json.loads((backup / 'backup_manifest.json').read_text())['status'] == 'ROLLBACK_PREPARED'
        installer.rollback_update(target, backup)
        assert not (target / installer.PENDING_NAME).exists()
        assert (target / 'app.py').read_text() == 'APP_VERSION = "TEKEL_OLD"\n'
        assert preserved(target) == before


def test_case_colliding_payload_paths_are_rejected_on_all_platforms() -> None:
    with fixture() as (source, target):
        first = json.loads((source / installer.MANIFEST_NAME).read_text())['payload_files'][0]
        rewrite_manifest(source, lambda data: data['payload_files'].append(dict(first, path='APP.PY')))
        expect_error(lambda: installer.install_update(source, target), 'duplicat')


def test_new_app_entrypoint_is_installed_first_despite_manifest_order() -> None:
    with fixture() as (source, target):
        rewrite_manifest(source, lambda data: data['payload_files'].reverse())
        original_write = installer._atomic_write
        code_writes = []

        def observe_order(path, data, mode):
            if path.name != installer.PENDING_NAME:
                code_writes.append(path.relative_to(target).as_posix())
                if path.name != 'app.py':
                    assert (target / 'app.py').read_bytes() == (source / 'app.py').read_bytes()
            return original_write(path, data, mode)

        with patch.object(installer, '_atomic_write', side_effect=observe_order):
            installer.install_update(source, target)
        assert code_writes[0] == 'app.py'


def test_old_app_entrypoint_is_restored_last_during_rollback() -> None:
    with fixture() as (source, target):
        installed = installer.install_update(source, target)
        original_write = installer._atomic_write
        code_writes = []

        def observe_order(path, data, mode):
            if path.name != installer.PENDING_NAME:
                code_writes.append(path.relative_to(target).as_posix())
                if path.name != 'app.py':
                    assert (target / 'app.py').read_bytes() == (source / 'app.py').read_bytes()
            return original_write(path, data, mode)

        with patch.object(installer, '_atomic_write', side_effect=observe_order):
            installer.rollback_update(target, Path(installed['backup']))
        assert code_writes[-1] == 'app.py'
