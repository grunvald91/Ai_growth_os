"""Map approved dramatic intent to controls supported by the local voice."""

EMOTIONS = {
    'neutral': ('neutral', 'нейтр', 'спокой'),
    'joyful': ('joyful', 'радост', 'радость', 'восторг'),
    'surprised': ('surprised', 'удивл', 'изумл'),
    'afraid': ('afraid', 'испуг', 'страх', 'напуган'),
    'anxious': ('anxious', 'тревог', 'тревож', 'беспокой', 'волнен'),
    'determined': ('determined', 'решим', 'решител', 'уверен'),
    'relieved': ('relieved', 'облегч'),
    'disappointed': ('disappointed', 'разочар', 'досад'),
    'irritated': ('irritated', 'раздраж', 'злост', 'сердит'),
    'tired': ('tired', 'устал', 'утомл'),
    'embarrassed': ('embarrassed', 'смущ', 'неловк'),
    'sad': ('sad', 'груст', 'грусть', 'печал', 'уныл'),
}

# These are directions, not emotion tokens sent to the synthesizer.
STYLES = {
    'neutral': ('neutral', 'normal'),
    'joyful': ('bright', 'normal'),
    'surprised': ('lift', 'normal'),
    'afraid': ('alert', 'fast'),
    'anxious': ('tense', 'fast'),
    'determined': ('firm', 'fast'),
    'relieved': ('ease', 'slow'),
    'disappointed': ('sigh', 'slow'),
    'irritated': ('clipped', 'fast'),
    'tired': ('weary', 'slow'),
    'sad': ('quiet', 'slow'),
    'embarrassed': ('quiet', 'slow'),
}


def approved_emotion(label):
    normalized = label.casefold().replace('ё', 'е').strip()
    if not normalized:
        return None
    return next((emotion for emotion, aliases in EMOTIONS.items()
                 if any(word.startswith(alias) for alias in aliases
                        for word in normalized.split())), None)
