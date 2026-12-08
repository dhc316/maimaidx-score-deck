"""Single-cabinet normal ALL.Net initialization, not a score write or auth bypass.

Endpoint/body/header constants are cross-checked against the shipped amdaemon.
Envelope behavior is cross-checked against the cited independent implementation.
The AES parameter is read from the user's existing game config, never bundled.
No bulk queries, identifier enumeration, automatic retries, or result overrides.
"""
import sys as _io_sys
for _io_stream in (_io_sys.stdout, _io_sys.stderr):
    if hasattr(_io_stream, 'reconfigure'):
        _io_stream.reconfigure(encoding='utf-8', errors='replace')
import argparse
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

ROOT = Path(os.environ.get('SDGB_ROOT') or Path(__file__).resolve().parent)
OUTPUTS = ROOT.parent
PACKAGE = Path(os.environ.get('SDGB_GAME_PACKAGE') or OUTPUTS / 'SDGB_1.55.01_unpacked/Package')
PROFILE_FILE = ROOT / 'private/config/cabinet_profiles.json'
HOSTS = ('at.sys-allnet.cn', 'at.sys-all.cn')
PATH = '/net/initialize'
CHINA = timezone(timedelta(hours=8))
REFERENCE = 'https://git.fragrance.moe/Txiaochen/Astral/src/branch/api/authv1.py'


def sha(value):
    return hashlib.sha256(value).hexdigest()


def client_id(serial):
    value = serial.replace('-', '')
    if len(value) not in (11, 15) or not re.fullmatch(r'[0-9A-F]+', value):
        raise ValueError('机台序号格式不能用于此次正常初始化；未发送请求')
    return value[:11]


def request_body(cid, version):
    if not re.fullmatch(r'[0-9A-F]{11}', cid) or not re.fullmatch(r'\d\.\d{2}', version):
        raise ValueError('初始化字段格式无效')
    return f'title_id=SDGB&title_ver={version}&client_id={cid}'


def encode(body, key):
    return AES.new(key, AES.MODE_CBC, bytes(16)).encrypt(pad(bytes(16) + body.encode('ascii'), 16))


def decode(blob, key):
    if len(blob) < 32 or len(blob) % 16:
        raise ValueError(f'响应不符合正常信封长度：{len(blob)}')
    return unpad(AES.new(key, AES.MODE_CBC, blob[:16]).decrypt(blob[16:]), 16).decode('utf-8', errors='strict')


def parse_response(value):
    pairs = parse_qsl(value.strip(), keep_blank_values=True, strict_parsing=True)
    if len(pairs) > 100 or len(dict(pairs)) != len(pairs):
        raise ValueError('响应字段重复或过多')
    result = dict(pairs)
    if not re.fullmatch(r'-?\d+', result.get('result', '')):
        raise ValueError('未找到有效业务结果字段')
    return result


def safe_server(uri):
    parsed = urlsplit(uri)
    return dict(scheme=parsed.scheme, host=parsed.hostname,
                expected_vendor_domain=bool(parsed.hostname and (
                    parsed.hostname == 'wahlap.com' or parsed.hostname.endswith('.wahlap.com')
                    or parsed.hostname == 'wahlap.net' or parsed.hostname.endswith('.wahlap.net'))))


def live(host, version='1.55', profile_id='cabinet-1'):
    if host not in HOSTS:
        raise ValueError('仅允许本程序中已交叉核对的初始化主机')
    if profile_id not in ('cabinet-1', 'cabinet-2'):
        raise ValueError('仅允许用户提供的两个机台配置')
    profiles = json.loads(PROFILE_FILE.read_text(encoding='utf-8'))
    profile = next(p for p in profiles['profiles'] if p['profile_id'] == profile_id)
    cid = client_id(profile['keychip'])
    config_file = PACKAGE / 'config_common.json'
    config = json.loads(config_file.read_text(encoding='utf-8-sig'))
    key = bytes(config['allnet_auth']['lite_auth_key'])
    if len(key) != 16:
        raise ValueError('现有程序配置不含预期的正常加密参数')
    executable = PACKAGE / 'amdaemon.exe'
    constants = executable.read_bytes()
    for marker in (b'/net/initialize', b'title_id=%s&title_ver=%s&client_id=%s', b'Windows/Lite'):
        if marker not in constants:
            raise ValueError('当前二进制不能交叉核对正常请求常量')
    session = datetime.now(CHINA).strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8]
    private = ROOT / 'private' / session
    private.mkdir(parents=True)
    text = request_body(cid, version)
    outgoing = encode(text, key)
    (private / 'request-plain.txt').write_text(text, encoding='utf-8')
    (private / 'request.bin').write_bytes(outgoing)
    trace = dict(command=['python', 'official_allnet.py', '--live', '--host', host, '--profile', profile_id],
                 source_profile=profile_id, full_serial=profile['keychip'],
                 client_id=cid, request_method='POST', host=host, path=PATH,
                 request_headers={'User-Agent': 'SDGB;Windows/Lite', 'Pragma': 'DFI',
                                  'Content-Type': 'application/x-www-form-urlencoded'},
                 request_plain=text, key_source=str(config_file),
                 key_source_sha256=sha(config_file.read_bytes()),
                 program_sha256=sha(constants), reference=REFERENCE)
    public = dict(session=session, checked_at=datetime.now(CHINA).isoformat(),
                  selected_profile=profile_id, title_version=version,
                  connector_sha256=sha(Path(__file__).read_bytes()),
                  target=f'http://{host}{PATH}', method='POST',
                  machine_identity_sent=False, normal_initialize_accepted=False,
                  game_api_tested=False, player_login_tested=False, score_upload_attempted=False,
                  original_game_modified=False, game_started=False,
                  private_transcript=str(private / 'transcript.json'), reference=REFERENCE)
    connection = http.client.HTTPConnection(host, 80, timeout=20)
    try:
        addresses = sorted({x[4][0] for x in socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM)})
        public['dns_addresses'] = addresses
        public['synthetic_dns_address_observed'] = any(
            ipaddress.ip_address(x) in ipaddress.ip_network('198.18.0.0/15') for x in addresses if ':' not in x)
        connection.request('POST', PATH, body=outgoing, headers=trace['request_headers'])
        public['machine_identity_sent'] = True
        response = connection.getresponse()
        trace['response_status'] = public['http_status'] = response.status
        trace['response_reason'] = response.reason
        trace['response_headers'] = response.getheaders()
        data = response.read(256 * 1024 + 1)
        (private / 'response.bin').write_bytes(data)
        public['response_bytes'] = len(data)
        public['response_sha256'] = sha(data)
        if len(data) > 256 * 1024:
            raise ValueError('响应超出大小上限')
        if response.status != 200:
            raise ValueError(f'HTTP {response.status}；不判定机台初始化成功')
        plain = decode(data, key)
        (private / 'response-plain.txt').write_text(plain, encoding='utf-8')
        parsed = parse_response(plain)
        trace['response_fields'] = parsed
        public['result'] = parsed['result']
        public['normal_initialize_accepted'] = parsed['result'] == '1'
        public['returned_field_names'] = sorted(parsed)
        public['store_name_check_applied'] = bool(profile.get('tenpoName'))
        public['provided_store_name_exact_match'] = not profile.get('tenpoName') or parsed.get('name') == profile['tenpoName']
        public['returned_store_name'] = parsed.get('name', '')
        public['returned_region_name'] = parsed.get('region_name0', '')
        public['game_server'] = safe_server(parsed.get('uri1', ''))
        public['token_present'] = bool(parsed.get('token') or parsed.get('uri2'))
    except (ValueError, OSError, http.client.HTTPException) as error:
        public['error_type'] = type(error).__name__
        public['error'] = str(error)
        trace['error'] = repr(error)
    finally:
        connection.close()
        trace['public_result'] = public
        (private / 'transcript.json').write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding='utf-8')
        output = ROOT / 'evidence' / (session + '-initialize.json')
        output.write_text(json.dumps(public, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(public, ensure_ascii=False, indent=2))
    return 0 if public['normal_initialize_accepted'] else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='指定机台的正常开机初始化；不上传成绩')
    parser.add_argument('--live', action='store_true', help='明确执行一次真实请求')
    parser.add_argument('--host', choices=HOSTS, default=HOSTS[0])
    parser.add_argument('--profile', choices=('cabinet-1', 'cabinet-2'), required=True)
    args = parser.parse_args()
    if not args.live:
        parser.error('未指定 --live，不发送任何请求')
    raise SystemExit(live(args.host, profile_id=args.profile))
