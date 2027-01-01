"""One normal GetGameSettingApi request, no player login or score writes.

Protocol is implemented from the current read-only CIL evidence. Keys/salt are
read from the local analysis files, not embedded in a source distribution.
TLS certificate verification remains enabled. Redirects and alternate APIs are forbidden.
"""
import sys as _io_sys
for _io_stream in (_io_sys.stdout, _io_sys.stderr):
    if hasattr(_io_stream, 'reconfigure'):
        _io_stream.reconfigure(encoding='utf-8', errors='replace')
import argparse
import hashlib
import http.client
import json
import re
import ssl
import subprocess
import uuid
import zlib
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from atomic_storage import atomic_bytes
from official_allnet import ROOT, PACKAGE, PROFILE_FILE, CHINA, client_id, sha

API = 'GetGameSettingApi'
ROUTE_PROFILE = 'documented-cn-1.55-202610'
ROUTE_SEGMENT = 'mE2s3Jhd'
ROUTE_REFERENCE = 'https://git.fragrance.moe/Txiaochen/Astral/src/commit/41909b916976317ed7fecbaa59e92534ed1895dc/docs/日志与主脚本指南.md'
MAX_WIRE = 2 * 1024 * 1024
MAX_PLAIN = 4 * 1024 * 1024
ASSEMBLY_SHA = '47218d1a44be62a21a6d100069f2a66f742e2d3b84ea14d32926bbe892d8c2df'


def string_assignment(file, field):
    text = file.read_text(encoding='utf-8')
    pattern = r'ldstr "(.*)"\r?\nIL_[0-9a-f]+: stsfld System.String ' + re.escape(field)
    found = re.findall(pattern, text)
    if len(found) != 1:
        raise ValueError('现有 CIL 证据无法唯一确定正常客户端参数')
    return found[0]


def local_parameters():
    dll = PACKAGE / 'Sinmai_Data/Managed/Assembly-CSharp.dll'
    if sha(dll.read_bytes()) != ASSEMBLY_SHA:
        raise ValueError('程序版本不同；拒绝沿用 1.55.01 的协议参数')
    from player_authorization import protect
    cache=ROOT/'private/config/transport-parameters.dpapi'
    if cache.is_file():
        data=json.loads(protect(cache.read_bytes(),decrypt=True))
        if data.get('assembly_sha256')!=ASSEMBLY_SHA:raise ValueError('通信参数缓存与程序集版本不匹配')
        key=bytes.fromhex(data['key']);iv=bytes.fromhex(data['iv']);salt=data['salt']
        if len(key)!=32 or len(iv)!=16 or not isinstance(salt,str):raise ValueError('通信参数缓存损坏')
        return key,iv,salt
    helper = ROOT.parent / 'tools/InspectGameIL.exe'
    if not helper.is_file():raise ValueError('缺少本地通信参数读取组件；请保留完整软件目录，不是机台联网失败')
    extracts={}
    for name, query in [('cipher-init.txt', 'Net.CipherAES::.cctor'),
                        ('packet-static.txt', 'Net.Packet.Packet::.cctor')]:
        target = ROOT / 'private' / name
        if target.exists():extracts[name]=target.read_text(encoding='utf-8')
        else:
            result = subprocess.run([str(helper), str(dll), 'method', query],
                                    capture_output=True, encoding='utf-8', errors='strict', timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if result.returncode != 0:
                raise ValueError('本地只读分析工具失败；没有发送请求')
            extracts[name]=result.stdout
    def pick(name,field):
        hits=re.findall(r'ldstr "(.*)"\r?\nIL_[0-9a-f]+: stsfld System.String '+re.escape(field),extracts[name])
        if len(hits)!=1:raise ValueError('无法唯一确定本机通信参数')
        return hits[0]
    key=pick('cipher-init.txt','Net.CipherAES::AesKey').encode('utf-8')
    iv=pick('cipher-init.txt','Net.CipherAES::AesIV').encode('utf-8')
    salt=pick('packet-static.txt','Net.Packet.Packet::ObfuscateParam')
    if len(key) != 32 or len(iv) != 16:
        raise ValueError('客户端普通传输参数长度异常')
    cache.parent.mkdir(parents=True,exist_ok=True)
    atomic_bytes(cache, protect(json.dumps(dict(assembly_sha256=ASSEMBLY_SHA,key=key.hex(),iv=iv.hex(),salt=salt)).encode('utf-8')))
    return key, iv, salt


def encode_json(value, key, iv):
    data = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    # The client constructs zlib framing 0x789c + raw deflate + Adler32.
    compressed = zlib.compress(data, level=6)
    return AES.new(key, AES.MODE_CBC, iv).encrypt(pad(compressed, 16))


def decode_json(wire, key, iv):
    if not wire or len(wire) % 16:
        raise ValueError('游戏响应长度不符合客户端传输格式')
    compressed = unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(wire), 16)
    decoder = zlib.decompressobj()
    data = decoder.decompress(compressed, MAX_PLAIN + 1)
    if len(data) > MAX_PLAIN or decoder.unconsumed_tail or not decoder.eof or decoder.unused_data:
        raise ValueError('游戏响应解压长度或边界异常')
    return json.loads(data.decode('utf-8'))


def validate_origin(uri):
    value = urlsplit(uri)
    if (value.scheme != 'https' or value.hostname != 'maimai-gm.wahlap.com'
            or value.username or value.password or value.port not in (None, 443, 42081)
            or value.query or value.fragment or not value.path.endswith('/')):
        raise ValueError('初始化返回的游戏服务地址不在此次精确目标范围内')
    return value


def setting_path(origin, salt):
    # Base servlet is from OperationData; current version route is from the cited
    # independent implementation, NOT falsely attributed to this older assembly.
    # NetQuery constructor appends the China model suffix before Packet.Obfuscator.
    transformed = hashlib.md5((API + 'MaimaiChn' + salt).encode('utf-8')).hexdigest()
    return origin.path + 'Maimai2Servlet/' + ROUTE_SEGMENT + '/' + transformed, transformed


def validate_identity(trace):
    public = trace['public_result']
    if (trace['source_profile'] != 'cabinet-2' or public.get('normal_initialize_accepted') is not True
            or public.get('provided_store_name_exact_match') is not True):
        raise ValueError('仅对门店完全匹配的第二个序号继续只读联调')
    profiles = json.loads(PROFILE_FILE.read_text(encoding='utf-8'))
    profile = next(p for p in profiles['profiles'] if p['profile_id'] == 'cabinet-2')
    if trace['client_id'] != client_id(profile['keychip']):
        raise ValueError('当前配置与初始化使用的序号不一致')
    if profile.get('tenpoName') and trace['response_fields']['name'] != profile['tenpoName']:
        raise ValueError('门店信息不一致')
    return trace['response_fields']


def live(transcript):
    transcript = Path(transcript).resolve()
    if not transcript.is_relative_to((ROOT / 'private').resolve()):
        raise ValueError('仅使用本次接入目录内的初始化记录')
    trace = json.loads(transcript.read_text(encoding='utf-8'))
    fields = validate_identity(trace)
    origin = validate_origin(fields['uri1'])
    key, iv, salt = local_parameters()
    cid = trace['client_id']
    # Location ID is returned in the normal initialization response, not invented.
    if not re.fullmatch(r'[0-9a-fA-F]{1,8}', fields['place_id']):
        raise ValueError('正常初始化返回的场所 ID 无法解析')
    request = dict(placeId=int(fields['place_id'], 16), clientId=cid)
    path, api_path = setting_path(origin, salt)
    user_agent = api_path + '#' + cid
    headers = {'User-Agent': user_agent, 'Content-Type': 'application/json',
               'Content-Encoding': 'deflate', 'Accept-Encoding': '',
               'charset': 'UTF-8', 'Mai-Encoding': '1.55', 'number': '0'}
    wire = encode_json(request, key, iv)
    session = datetime.now(CHINA).strftime('%Y%m%d-%H%M%S-game-') + uuid.uuid4().hex[:8]
    directory = ROOT / 'private' / session
    directory.mkdir(parents=True)
    (directory / 'request.json').write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding='utf-8')
    (directory / 'request.bin').write_bytes(wire)
    public = dict(session=session, selected_profile='cabinet-2', api=API,
                  target_host=origin.hostname, method='POST',
                  route_profile=ROUTE_PROFILE, route_reference=ROUTE_REFERENCE,
                  tls_verification_enabled=True, request_sent=False,
                  valid_game_setting_response=False, player_login_tested=False,
                  score_upload_attempted=False, original_game_modified=False,
                  connector_sha256=sha(Path(__file__).read_bytes()),
                  initialization_session=trace['public_result']['session'],
                  private_transcript=str(directory / 'transcript.json'))
    record = dict(source_initialization=str(transcript), method='POST', path=path,
                  headers=headers, body=request, parameters_source='Current 1.55.01 assembly CIL; no game execution')
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    connection = http.client.HTTPSConnection(origin.hostname, origin.port or 443, timeout=20, context=context)
    try:
        connection.connect()
        certificate = connection.sock.getpeercert()
        public['tls_version'] = connection.sock.version()
        public['certificate_issuer'] = certificate.get('issuer')
        connection.request('POST', path, wire, headers)
        public['request_sent'] = True
        response = connection.getresponse()
        public['http_status'] = response.status
        record['response_headers'] = response.getheaders()
        blob = response.read(MAX_WIRE + 1)
        (directory / 'response.bin').write_bytes(blob)
        public['response_bytes'] = len(blob)
        public['response_sha256'] = sha(blob)
        if len(blob) > MAX_WIRE:
            raise ValueError('游戏服务响应过大')
        if response.status != 200:
            raise ValueError(f'游戏服务返回 HTTP {response.status}，不视为接入成功')
        value = decode_json(blob, key, iv)
        (directory / 'response.json').write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        record['response'] = value
        public['response_root_fields'] = sorted(value) if isinstance(value, dict) else []
        public['valid_game_setting_response'] = (
            isinstance(value, dict) and isinstance(value.get('gameSetting'), dict)
            and bool(value['gameSetting'])
        )
        if public['valid_game_setting_response']:
            public['game_setting_field_names'] = sorted(value['gameSetting'])
        else:
            public['error'] = '响应中没有预期的 gameSetting 对象'
    except (ValueError, OSError, zlib.error, http.client.HTTPException) as error:
        public['error_type'] = type(error).__name__
        public['error'] = str(error)
        record['error'] = repr(error)
    finally:
        connection.close()
        record['public_result'] = public
        (directory / 'transcript.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        path = ROOT / 'evidence' / (session + '.json')
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(public, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as error:
            print(f'公开证据写入失败：{error}', file=_io_sys.stderr)
    print(json.dumps(public, ensure_ascii=False, indent=2))
    return 0 if public['valid_game_setting_response'] else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='只读官服游戏配置联调，不登录玩家或上传成绩')
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--initialization', required=True, type=Path)
    args = parser.parse_args()
    if not args.live:
        parser.error('未指定 --live；不发送请求')
    raise SystemExit(live(args.initialization))
