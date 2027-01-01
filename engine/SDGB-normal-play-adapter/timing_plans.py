"""Exact whole-round timing for adaptive and user-entered custom waits."""
def custom_plan(seconds,count):
    if type(seconds) is not int or not 1<=seconds<=600:raise ValueError('自定义等待时间需为1～600的整数秒')
    if type(count) is not int or count not in (1,2,3,4):raise ValueError('每轮支持单首、两首、标准三曲或四首')
    edges=[(seconds*i+count-1)//count for i in range(count+1)]
    return dict(mode='custom',round_seconds=seconds,track_count=count,track_intervals=[b-a for a,b in zip(edges,edges[1:])],rounding='ceil(total_seconds * track_index / track_count)')
def validate_plan(plan,count):
    if isinstance(plan,dict) and plan.get('mode')=='custom':
        expected=custom_plan(plan.get('round_seconds'),count)
        if plan!=expected or type(plan['track_count']) is not int or any(type(x) is not int for x in plan['track_intervals']):
            raise ValueError('自定义等待计划与总秒数或首数不一致')
        return list(plan['track_intervals'])
    from music_timing import validate_plan as adaptive_validate
    return adaptive_validate(plan,count)
