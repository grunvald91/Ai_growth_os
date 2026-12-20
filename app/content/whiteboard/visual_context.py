"""Local, non-billable visual phase map derived from the selected storyboard."""
from .contracts import (
    DEFAULT_CALL_TO_ACTION, DEFAULT_MIDDLE_CALL_TO_ACTION, cta_location,
)


def visual_story_context(storyboard, request):
    location = cta_location(storyboard, request.cta_position)
    flat = [(i, j, beat) for i, scene in enumerate(storyboard.scenes)
            for j, beat in enumerate(scene.beats)]
    cta_index = None
    if location is not None:
        i, j = location
        j = len(storyboard.scenes[i].beats) - 1 if j is None else j
        expected = request.call_to_action or (
            DEFAULT_MIDDLE_CALL_TO_ACTION if request.cta_position == 'middle' else DEFAULT_CALL_TO_ACTION)
        cta_index = next((k for k, (si, bi, beat) in enumerate(flat)
                          if (si, bi) == (i, j) and beat.narration == expected), None)
    known = request.cta_position == 'off' or cta_index is not None
    authored = [k for k in range(len(flat)) if k != cta_index]
    packaging = storyboard.packaging
    roles = packaging.roles if packaging is not None else None
    role_map = dict(zip(authored, roles)) if known and roles is not None and len(roles) == len(authored) else {}
    scenes = [{'scene_index': i, 'cta_position': request.cta_position,
               'cta_position_verified': known, 'beats': []} for i in range(len(storyboard.scenes))]
    for k, (i, j, _) in enumerate(flat):
        phase = ('uninterrupted' if request.cta_position == 'off' else
                 'unknown' if cta_index is None else
                 'cta' if k == cta_index else 'before_cta' if k < cta_index else 'after_cta')
        scenes[i]['beats'].append({'beat_index': j, 'phase': phase,
            'role': role_map.get(k), 'last_authored_beat': known and bool(authored) and k == authored[-1]})
    # Scene-only slices contain phase/role metadata, never a later answer or
    # another scene's narration. Full context is useful to the visual critic.
    return {'topic': request.topic, 'cta_position': request.cta_position,
            'cta_position_verified': known, 'ending': packaging.ending if packaging else None,
            'central_question': packaging.central_question if packaging else None,
            'central_answer': packaging.central_answer if packaging else None,
            'visual_payoff': packaging.visual_payoff if packaging else None,
            'scenes': scenes}


def visual_context_kwargs(provider, **kwargs):
    """Only production/context-aware adapters receive the extra keyword arguments.

    GuardedStage wraps provider operations but this pure capability lookup neither
    starts a provider operation nor consumes a call from the job ledger.
    """
    adapter = getattr(provider, 'provider', provider)
    return kwargs if getattr(adapter, 'supports_visual_context', False) is True else {}
