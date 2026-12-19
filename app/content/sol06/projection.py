"""Canonical model inputs: SOL-02 facts first, external evidence only by allowlist."""
from __future__ import annotations

SCENE_ACTION = {'animator', 'facial_artist', 'qa_motion', 'qa_continuity'}
SCENE_SOUND = {'sound_designer', 'qa_sound', 'music_editor'}
SCENE_SPEECH = {'facial_artist', 'picture_editor', 'qa_speech_action', 'qa_sound'}
CANONICAL = {
    'object_spec', 'action_catalog', 'approved_lines', 'line_spec', 'scene_index',
    'scene_before', 'scene_after',
}


class PassportProjection:
    def __init__(self, doc):
        self.doc = doc
        self.objects = {x['id']: x for x in doc['world']['objects']}
        self.scenes = {x['id']: x for x in doc['camera']['shots']}
        self.speech = {x['id']: x for x in doc['dialogue']['speech']}
        self.speakers = {x['id']: x for x in doc['dialogue']['speakers']}
        self.action_ids = {x['id'] for x in doc['staging']['actions']}
        self.sound_ids = {x['id'] for x in doc['sound']['cues']}

    def selection(self, steps, roles):
        scene, motion_scene, sound_scene, action, sound_event = (
            set() for _ in range(5))
        for step in steps:
            role = roles.get(step.role)
            if role is None:
                continue
            item = step.item_id
            if role.item_scope == 'scene' and item in self.scenes:
                if set(role.context_fields) & {'scene_before', 'scene_after'}:
                    scene.add(item)
                if step.role in SCENE_ACTION:
                    motion_scene.add(item)
                if step.role in SCENE_SOUND:
                    sound_scene.add(item)
            if step.role == 'animator' and item in self.action_ids:
                action.add(item)
            if step.role == 'sound_designer' and item in self.sound_ids:
                sound_event.add(item)
        return dict(scene=sorted(scene), motion_scene=sorted(motion_scene),
                    sound_scene=sorted(sound_scene), action=sorted(action), sound_event=sorted(sound_event))

    def context(self, step, cfg, supplied, data):
        item = step.item_id
        fields = set(cfg.context_fields)
        ctx = {k: v for k, v in supplied.items() if k not in CANONICAL}
        fps = self.doc['fps']
        def line(row):
            return {k: row[k] for k in ('id', 'speaker', 'text', 'start', 'end')}

        if 'approved_lines' in fields:
            lines = [{k: row[k] for k in ('id', 'speaker', 'text')} for row in self.speech.values()]
            if 'approved_lines' in supplied and supplied['approved_lines'] != lines:
                raise ValueError(f'{step.id}: approved text differs from SOL-02')
            ctx['approved_lines'] = lines
        if 'line_spec' in fields:
            spec = line(self.speech[item])
            if 'line_spec' in supplied and supplied['line_spec'] != spec:
                raise ValueError(f'{step.id}: speech window differs from SOL-02')
            ctx['line_spec'] = {**spec, 'speaker_spec': self.speakers[spec['speaker']], 'fps': fps}
        if 'object_spec' in fields and item in self.objects:
            ctx['object_spec'] = self.objects[item]
        if 'scene_index' in fields:
            ctx['scene_index'] = [{k: shot[k] for k in ('id', 'start', 'end')}
                                  for shot in self.scenes.values()]
        if 'action_catalog' in fields:
            ctx['action_catalog'] = data['catalog']

        if item in self.scenes and cfg.item_scope == 'scene':
            shot = self.scenes[item]
            start, end = shot['start'], shot['end']
            # Camera-facing roles receive camera geometry; others see only identity/clock.
            ctx['scene'] = {k: shot[k] for k in ('id', 'start', 'end')}
            ctx['scene']['fps'] = fps
            if cfg.role in {'cinematographer', 'lighting_artist', 'picture_editor', 'qa_composition'}:
                ctx['scene']['camera'] = shot
            actions = [x for x in data['actions'].values()
                       if x['action']['start'] < end and start < x['action']['end']]
            if cfg.role in SCENE_ACTION:
                ctx['scene_actions'] = actions if cfg.role == 'animator' else [x['action'] for x in actions]
            if cfg.role in SCENE_SOUND:
                layers={'sound_designer':{'effect'},'music_editor':{'music'}}.get(cfg.role,{'effect','music','ambience'})
                ctx['sound_events'] = [x for x in data['sounds'].values()
                    if x['layer'] in layers and x['time']['start_frame'] < end and start < x['time']['end_frame']]
            if cfg.role in SCENE_SPEECH:
                ctx['scene_lines'] = [line(row) for row in self.speech.values() if row['start'] < end and start < row['end']]
            boundary = data['boundaries'].get(item, {})
            relevant = {shot['subject']}
            for action in actions:
                relevant.update(action['initial_state'])
            for key, edge in (('scene_before','before'),('scene_after','after')):
                if key in fields:
                    ctx[key] = {oid: state for oid, state in boundary[edge].items() if oid in relevant}

        if cfg.role == 'animator' and item in self.action_ids:
            ctx['action_spec'] = data['actions'][item]
        if cfg.role == 'sound_designer' and item in self.sound_ids:
            ctx['sound_event'] = data['sounds'][item]
        if cfg.item_scope == 'project' and cfg.role in {'researcher','screenwriter','dramaturge','director','qa_story'}:
            ctx['project_clock'] = {'fps': fps, 'frames': self.doc['frames']}
        return ctx
