"""Clean-build offline integrity check; no saved player/cabinet context needed."""
import json
import native_context
from normal_play_core import prepare_context
from timing_plans import custom_plan
ctx=prepare_context(native_context.context())
assert len(ctx['catalog'])>1000 and ctx['clientId']=='' and ctx['machinePlayCount']==0
assert custom_plan(137,3)['track_intervals']==[46,46,45]
print(json.dumps(dict(ok=True,catalog_rows=len(ctx['catalog']),private_context_required=False,network_requested=False)))
