"""Measured readiness inventory. Reads only public local contract evidence."""
from collections import Counter
from pathlib import Path
import json
import sys

from scripts.sol11.live import text_assignments
from scripts.sol11.live_contract import AUTHOR, REVIEWER
from scripts.sol11.audit import roles


def report(out):
    out=Path(out)
    contract=json.loads((out/'live-contract/live-contract.json').read_text())
    assert contract['real_model_calls']==0 and contract['replay_requests']==0
    observed=Counter((r['role'],r['model']) for r in contract['calls'])
    assignment=text_assignments(AUTHOR,REVIEWER)
    merged={r:m for group in assignment.values() for r,(_,m) in group.items()}
    inventory=[]
    for row in roles():
        name=row['role'];phase=row['stage']
        if phase.startswith(('SOL-07','SOL-08','SOL-11')) and name in merged:
            model=merged[name]
            row.update(assignment='SOL07_AUTHOR_MODEL' if model==AUTHOR else 'SOL07_REVIEW_MODEL',
                       mock_model=model, mock_requests=observed[name,model],
                       readiness='text_contract_mock_verified' if observed[name,model] else 'text_contract_available_not_exercised',
                       real_provider_support='unverified',live='owner-gated text gateway; no real calls')
        elif phase=='SOL-09':
            row.update(assignment=None,readiness='local_simulator_only_in_trial',real_provider_support='unverified')
        elif phase=='SOL-10':
            row.update(assignment=None,readiness='deterministic_checks_and_optional_media_transport_mock',real_provider_support='unverified')
        else:
            row.update(assignment=None,readiness='existing_contract_not_in_text_trial',real_provider_support='unverified')
        inventory.append(row)
    result=dict(real_calls=0,roles=inventory,configuration={
        'workflow':'.github/workflows/servgo-sol11-live.yml','gateway':'app/content/sol06/providers.py',
        'variables':['SOL11_LIVE_ENABLED','SOL07_AUTHOR_MODEL','SOL07_REVIEW_MODEL'],
        'protected_environment':'sol07-live','credential_reference':'SOL07_TEST_CLAUDEHUB_KEY',
        'actual_variable_values':'not verified; must be checked by owner before authorization',
        'platform_defaults_source':'app/core/config.py',
        'platform_defaults':{'llm_model':'kimi-2.7','llm_fallback_models':'grok-4.7','dispatcher_llm_model':'deepseek-v4.1-flash','llm_schema_repair_model':'deepseek-v4.1-flash'},
        'note':'Defaults are not assignments or verified capability; dispatcher/schema-repair not used by this CLI.'},
        requests={'mock_measured':contract['text_requests'],'mock_replay':contract['replay_requests'],
                  'formula':'11*F + A + P + 2*L + 4 for fiction, no CTA, no corrective revisions',
                  'example':{'fragments':5,'actors':2,'prop_types':3,'locations':1,'initial_estimate':66,'proposed_cap':80},
                  'hard_cap_max':100,'max_output_tokens':2048,'transport_retries':0},
        stop_and_recovery={'before_dispatch':'persistent serial reservation; global cap and STOP file',
                           'after_uncertain':'persistent stop; operator reconciliation before any further calls',
                           'resume':'same private state and configuration; completed scoped calls cached; no replay of uncertain dispatch',
                           'github_runner':'fresh runner does not restore private state automatically; cancel stops job, not already dispatched provider request'},
        handoff={'verified_mock':'source -> scenario passport -> typed staging -> raw gate -> existing SOL-08 compiler',
                 'sol09':'compiled bundle and exact approved lines with author direction',
                 'sol10':'existing media inspection and repair; live models not enabled; separate live-contract media CI artifact',
                 'actual_real_text':'not run; no real media model support asserted'})
    (out/'live-readiness.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')


if __name__=='__main__':
    report(sys.argv[1])
