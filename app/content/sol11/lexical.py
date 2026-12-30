"""Small, offline lexical primitives; not a Russian sentence parser."""
from functools import lru_cache
import re

CHARACTER_LABELS = frozenset({
    'другой человек', 'другой мужчина', 'человек', 'мужчина',
    'курьер', 'получатель', 'герой',
})
SUBJECT_PRONOUNS = frozenset({'он', 'она', 'они'})
OBJECT_PRONOUNS = frozenset({'нему', 'ней', 'него', 'нее', 'неё', 'его', 'ему', 'её', 'ее', 'ей', 'им', 'ним'})
NEGATIVE = re.compile(r'\b(?:не|ни|нет|никогда|никто|никого|никому|ничто|ничего|нельзя|невозможно|никак)\b', re.I)
DIRECTIONS = {'спокойно': 'спокойствие', 'грустно': 'грусть', 'радостно': 'радость',
              'смущенно': 'смущение', 'смущённо': 'смущение', 'взволнованно': 'тревога'}
CONNECTIVE = re.compile(r'^(?:по дороге|затем|потом|после этого|снова)\s+', re.I)


@lru_cache(maxsize=1)
def morphology():
    # Dictionary-only analyses: never use unknown-word prediction to create
    # characters. The pinned dictionary is local, with no API calls.
    import pymorphy3
    return pymorphy3.MorphAnalyzer(lang='ru')


@lru_cache(maxsize=1024)
def name_lemmas(word, nominative=False):
    parsed = [p for p in morphology().parse(word) if p.is_known]
    if any(p.tag.POS in ('PRCL', 'CONJ', 'ADVB', 'PREP', 'INTJ', 'NPRO') for p in parsed):
        return frozenset()
    return frozenset(p.normal_form.replace('ё', 'е') for p in parsed
                     if 'Name' in p.tag and 'anim' in p.tag
                     and (not nominative or 'nomn' in p.tag))


def is_participant_label(label):
    return label.casefold() in CHARACTER_LABELS or (
        bool(label) and label[0].isupper() and bool(name_lemmas(label, nominative=True)))


def name_matches(label, mention):
    if label.casefold() == mention.casefold():
        return True
    known = name_lemmas(label, nominative=True)
    return bool(known and known.intersection(name_lemmas(mention)))
