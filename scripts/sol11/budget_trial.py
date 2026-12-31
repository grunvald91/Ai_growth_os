"""Local contract proof for the proposed five-fragment run and cap exhaustion."""
import argparse
import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx

from app.content.sol06.providers import GATEWAY, LiveModelAdapter
from app.content.sol11.pipeline import read, write
from scripts.sol11.live import run_text_trial
from scripts.sol11.live_contract import AUTHOR, REVIEWER, DESCRIPTION, LocalProvider


async def run(out, state):
    config = read(Path(__file__).with_name('first-live-trial.json'))

    async def execute(description, folder, cap):
        provider = LocalProvider(description)
        async with httpx.AsyncClient(base_url=GATEWAY+'/', transport=httpx.MockTransport(provider),
                                     follow_redirects=False, trust_env=False) as client:
            adapter = LiveModelAdapter(SimpleNamespace(xai_base_url=GATEWAY, xai_api_key='public-local-mock'),
                                       allowed_models=[AUTHOR, REVIEWER], max_output_tokens=2048, client=client)
            args = dict(state=state/folder, out=out/folder, transport=adapter, author=AUTHOR,
                        reviewer=REVIEWER, max_calls=cap, simulated=True)
            result = await run_text_trial(description, **args)
            calls = len(provider.calls)
            repeated = await run_text_trial(description, **args)
            assert calls == result['calls'] == repeated['calls'] == len(provider.calls), result
            assert not result['publish_allowed'] and not repeated['publish_allowed']
            assert repeated['stage'] == result['stage'] and repeated['stop_reason'] == result['stop_reason']
            return result, provider.plan

    cap = config['max_calls']
    proposal, plan = await execute(config['description'], 'proposal', cap)
    fragments = plan['outline']['fragments']
    assert len(fragments) == config['fragments'] and len({f['location'] for f in fragments}) == config['locations']
    assert [a['action_type'] for a in plan['actions']] == config['actions']
    assert sum(e['kind'] == 'actor' for e in plan['outline']['entities']) == config['actors']
    assert proposal['stage'] == 'assembled' and proposal['calls'] == config['estimated_requests'], proposal
    stopped, _ = await execute(DESCRIPTION, 'exhausted', cap)
    assert stopped['calls'] == cap and stopped['stop_reason'] == 'trial_call_limit', stopped
    assert stopped['stage'] != 'assembled' and not (state/'exhausted'/'handoff').exists()
    report = dict(configuration=config, proposal=proposal, exhausted=stopped, replay_requests=0,
                  real_model_calls=0)
    write(out/'budget-trial.json', report)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.out, args.state))
