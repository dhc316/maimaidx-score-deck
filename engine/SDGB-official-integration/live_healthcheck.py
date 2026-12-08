"""Two explicit real service requests for cabinet-2; never writes player data."""
import sys as _io_sys
for _io_stream in (_io_sys.stdout, _io_sys.stderr):
    if hasattr(_io_stream, 'reconfigure'):
        _io_stream.reconfigure(encoding='utf-8', errors='replace')
import argparse
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from official_allnet import ROOT, CHINA, sha
from engine_command import python_command


def main():
    parser = argparse.ArgumentParser(description='第二台机台的真实官服联网检查；不登录玩家、不上传成绩')
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    if not args.live:
        parser.error('未指定 --live，不发送请求')
    (ROOT / 'evidence').mkdir(exist_ok=True)
    (ROOT / 'private').mkdir(exist_ok=True)
    session = datetime.now(CHINA).strftime('%Y%m%d-%H%M%S-health-') + uuid.uuid4().hex[:8]
    log = dict(session=session, selected_profile='cabinet-2', commands=[],
               machine_initialize_ok=False, game_setting_ok=False,
               player_login_tested=False, score_upload_attempted=False,
               original_game_modified=False, game_started=False)
    env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')

    def run(arguments):
        command = python_command(arguments)
        result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                                encoding='utf-8', timeout=90, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        log['commands'].append(dict(command=command, stdin=None, exit_code=result.returncode,
                                    stdout=result.stdout, stderr=result.stderr))
        return result

    exit_code = 2
    try:
        initial = run(['official_allnet.py', '--live', '--host', 'at.sys-allnet.cn', '--profile', 'cabinet-2'])
        auth = json.loads(initial.stdout)
        log['initialization_evidence'] = auth
        log['machine_initialize_ok'] = initial.returncode == 0 and auth['normal_initialize_accepted'] is True
        if not log['machine_initialize_ok'] or auth.get('provided_store_name_exact_match') is not True:
            raise ValueError('初始化未成功或门店不匹配；没有继续访问游戏接口')
        game = run(['official_game_readonly.py', '--live', '--initialization', auth['private_transcript']])
        config = json.loads(game.stdout)
        log['game_evidence'] = config
        log['game_setting_ok'] = game.returncode == 0 and config['valid_game_setting_response'] is True
        exit_code = 0 if log['game_setting_ok'] else 2
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        log['error'] = f'{type(error).__name__}: {error}'
    finally:
        log['source_sha256'] = {name: sha((ROOT / name).read_bytes()) for name in
                                 ('official_allnet.py', 'official_game_readonly.py', 'live_healthcheck.py')}
        log['exit_code'] = exit_code
        target = ROOT / 'evidence' / (session + '.json')
        target.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(dict(machine_initialize_ok=log['machine_initialize_ok'],
                              game_setting_ok=log['game_setting_ok'],
                              score_upload_attempted=False, evidence=str(target),
                              exit_code=exit_code), ensure_ascii=False, indent=2))
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
