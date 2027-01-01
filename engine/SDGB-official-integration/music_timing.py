"""Read local CRI HCA duration metadata; no audio decode, keys or network needed."""
import hashlib,math
import xml.etree.ElementTree as ET
from functools import lru_cache
from fractions import Fraction
from pathlib import Path

def roots(package):
    package=Path(package);option=package/'option'
    streaming=package/'Sinmai_Data/StreamingAssets'
    paths=[p for p in sorted(option.iterdir(),reverse=True) if p.is_dir()] if option.is_dir() else []
    if streaming.is_dir():
        paths.extend(p for p in sorted(streaming.iterdir(),reverse=True) if p.name!='A000' and p.is_dir())
    return paths+[streaming/'A000']

def _tag(data):return bytes(b&0x7f for b in data)

@lru_cache(maxsize=2048)
def _probe(path,size,mtime_ns):
    path=Path(path)
    with path.open('rb') as f:
        head=f.read(65536)
        if len(head)<16 or head[:4]!=b'AFS2':raise ValueError('音频不是支持的AFS2/HCA资源：'+path.name)
        offset_size,id_size=head[5],head[6];count=int.from_bytes(head[8:12],'little');alignment=int.from_bytes(head[12:14],'little')
        if count!=1 or offset_size not in (1,2,4,8) or not 0<id_size<=8 or not alignment:raise ValueError('音频包含多个流或未知AFS2结构，不能猜时长：'+path.name)
        table=16+count*id_size
        offsets=[int.from_bytes(head[table+i*offset_size:table+(i+1)*offset_size],'little') for i in range(count+1)]
        start=((offsets[0]+alignment-1)//alignment)*alignment;end=offsets[1]
        if not table+2*offset_size<=start<end<=size:raise ValueError('音频流边界异常：'+path.name)
        f.seek(start);h=f.read(min(4096,end-start))
        if len(h)<24 or _tag(h[:4])!=b'HCA\0' or _tag(h[8:12])!=b'fmt\0':raise ValueError('音频没有可读取的HCA时长头：'+path.name)
        header_size=int.from_bytes(h[6:8],'big');channels=h[12];rate=int.from_bytes(h[13:16],'big');blocks=int.from_bytes(h[16:20],'big');delay=int.from_bytes(h[20:22],'big');padding=int.from_bytes(h[22:24],'big')
        if not 24<=header_size<=len(h) or not 1<=channels<=16 or not 8000<=rate<=192000 or not blocks:raise ValueError('HCA时长元数据异常：'+path.name)
        samples=blocks*1024-delay-padding
        if samples<=0:raise ValueError('HCA有效样本数异常：'+path.name)
        if _tag(h[24:28]) in (b'comp',b'dec\0'):
            block_size=int.from_bytes(h[28:30],'big')
            if block_size<=0 or header_size+blocks*block_size>end-start:raise ValueError('HCA样本计数与文件长度不一致：'+path.name)
        return dict(codec='HCA',asset_path=str(path),asset_bytes=size,sample_rate=rate,sample_count=samples,encoded_blocks=blocks,encoder_delay=delay,encoder_padding=padding,seconds=round(samples/rate,6),header_sha256=hashlib.sha256(h[:header_size]).hexdigest())

def probe_audio(path):
    path=Path(path);stat=path.stat();return dict(_probe(str(path),stat.st_size,stat.st_mtime_ns))

def duration_from_xml(package,xml,music_id=None):
    xml=Path(xml);tree=ET.parse(xml).getroot();mid=int(tree.findtext('./name/id'))
    if music_id is not None and mid!=music_id:raise ValueError('自适应计时的曲目XML身份不匹配')
    cue=tree.findtext('./cueName/id')
    if cue is None:raise ValueError('曲目缺少音频cue映射，不能用动画ID猜时长')
    filename='music%06d.awb'%int(cue)
    audio=next((root/'SoundData'/filename for root in roots(package) if (root/'SoundData'/filename).is_file()),None)
    if audio is None:raise ValueError('没有找到本机音频：'+filename)
    result=probe_audio(audio);result.update(music_id=mid,title=tree.findtext('./name/str',''),cue_id=int(cue),metadata_path=str(xml));return result

def duration_for_music(package,music_id):
    xml=next((root/'music'/('music%06d'%music_id)/'Music.xml' for root in roots(package) if (root/'music'/('music%06d'%music_id)/'Music.xml').is_file()),None)
    if xml is None:raise ValueError('没有找到曲目XML：'+str(music_id))
    return duration_from_xml(package,xml,music_id)

def adaptive_plan(durations):
    if len(durations) not in (1,2,3,4):raise ValueError('自适应计时需要1、2、3或4首曲目')
    offset=Fraction(0);previous=0;intervals=[]
    for d in durations:
        if not isinstance(d,dict) or type(d.get('sample_count')) is not int or type(d.get('sample_rate')) is not int or d['sample_count']<=0 or d['sample_rate']<=0:raise ValueError('自适应计时缺少真实音频样本元数据')
        offset+=Fraction(d['sample_count'],d['sample_rate'])+Fraction(60,len(durations));boundary=math.ceil(offset);intervals.append(boundary-previous);previous=boundary
    return dict(mode='adaptive',durations=durations,overhead_seconds=60,round_seconds=previous,track_intervals=intervals,music_seconds=round(sum(d['sample_count']/d['sample_rate'] for d in durations),6),rounding='ceil(sum(audio_samples/sample_rate)+60)',source='local AWB/HCA fmt sample metadata; includes the game audio asset leading/trailing silence')

def adaptive_from_cases(package,cases):
    return adaptive_plan([duration_from_xml(package,c['catalog_match']['metadata'],c['packet_music_id']) for c in cases])

def validate_plan(plan,count):
    if type(count) is not int or not isinstance(plan,dict) or plan.get('mode')!='adaptive' or not isinstance(plan.get('durations'),list) or len(plan['durations'])!=count:raise ValueError('自适应计时计划不完整')
    rebuilt=adaptive_plan(plan['durations'])
    if plan!=rebuilt or any(type(plan[k]) is not int for k in ('round_seconds','overhead_seconds')) or any(type(x) is not int for x in plan['track_intervals']):
        raise ValueError('自适应时长未等于曲目实际时长总和加60秒')
    return list(plan['track_intervals'])
