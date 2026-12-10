"""Clean-build offline integrity check; no saved player/cabinet context needed."""
import json,sys
import native_context
from normal_play_core import prepare_context,load_playlog_schema
from timing_plans import custom_plan
from bridge_assets import bundled_bridge,probe_bridge
ctx=prepare_context(native_context.context())
assert len(ctx['catalog'])>1000 and ctx['clientId']=='' and ctx['machinePlayCount']==0
assert custom_plan(137,3)['track_intervals']==[46,46,45]
schema=load_playlog_schema();program=bundled_bridge(required=True);probe_bridge(program)
prepared=False
if '--prepare-bridge' in sys.argv:
    from unittest.mock import patch
    from player_authorization import prepare_bridge
    with patch('bridge_assets.compile_bridge',side_effect=AssertionError('Release must not invoke a compiler')):program=prepare_bridge()
    probe_bridge(program);prepared=True
print(json.dumps(dict(ok=True,catalog_rows=len(ctx['catalog']),schema_fields=len(schema),prebuilt_bridge_offline_started=True,bridge_prepared_without_compiler=prepared,private_context_required=False,network_requested=False)))
