import re
from collections import Counter


def utterances(segments, voices, duration):
    voices = sorted(voices, key=lambda voice: voice.start)
    labels = {}
    for voice in voices:
        labels.setdefault(voice.speaker, len(labels) + 1)

    def pieces():
        for segment in segments:
            if segment.words:
                # The end-to-end head supplies wording and punctuation.
                for word in segment.words:
                    yield word.start, word.end, word.text
            elif segment.text.strip():
                yield segment.start, segment.end, segment.text

    result = []
    active = []
    cursor = 0
    for start, end, text in sorted(pieces(), key=lambda piece: piece[0]):
        text = text.strip()
        if not text:
            continue
        start = min(duration, max(0, start))
        end = min(duration, max(start, end))
        while cursor < len(voices) and voices[cursor].start <= end + 0.35:
            active.append(voices[cursor])
            cursor += 1
        active = [voice for voice in active if voice.end >= start - 0.35]

        def rank(voice):
            overlap = min(voice.end, end) - max(voice.start, start)
            distance = abs((voice.start + voice.end) - (start + end))
            return overlap, -distance

        best = max(active, key=rank, default=None)
        speaker = labels[best.speaker] if best and rank(best)[0] >= -0.35 else None
        word = {"start": round(start, 3), "end": round(end, 3), "text": text}
        previous = result[-1] if result else None
        if (previous and previous["speaker"] == speaker and start - previous["end"] < 1.4
                and end - previous["start"] <= 24 and len(previous["text"]) < 320):
            separator = "" if text[0] in ".,!?;:…»)]" or previous["text"][-1] in "«([" else " "
            previous["text"] += separator + text
            previous["end"] = max(previous["end"], word["end"])
            previous["words"].append(word)
        else:
            result.append({**word, "speaker": speaker, "words": [word]})
    return result


STOP = set("""это есть чтобы если когда какой какие такая такие такой только очень потом
тогда здесь вообще потому поэтому можно нужно надо будет были было быть есть просто
который которые которая своих своей этого этой этот этих этом нашему сейчас дальше
говорит говорит также более менее хорошо понятно значит скажем например собственно
actually about because which their there these those would should could thing going
really think right okay with from where have will then just some them your what""".split())


def terms(text):
    return [word for word in re.findall(r"[^\W\d_]{4,}", text.lower()) if word not in STOP]


def topics(lines):
    if not lines:
        return []
    words = [terms(line["text"]) for line in lines]
    cuts = [0]
    for index in range(1, len(lines)):
        elapsed = lines[index]["start"] - lines[cuts[-1]]["start"]
        gap = lines[index]["start"] - lines[index - 1]["end"]
        if elapsed < 25:
            continue
        left = {word[:5] for part in words[max(cuts[-1], index - 4):index] for word in part}
        right = {word[:5] for part in words[index:index + 4] for word in part}
        shift = min(len(left), len(right)) >= 8 and len(left & right) / len(left | right) < 0.13
        remaining = lines[-1]["end"] - lines[index]["start"]
        if remaining >= 15 and (gap >= 5 or elapsed >= 150 or (elapsed >= 55 and shift)):
            cuts.append(index)
    global_terms = Counter(word[:5] for part in words for word in part)
    result = []
    for number, (a, b) in enumerate(zip(cuts, [*cuts[1:], len(lines)]), 1):
        section = [word for part in words[a:b] for word in part]
        counts = Counter(word[:5] for word in section)
        variants = Counter(section)
        ranked = sorted(counts, key=lambda stem: (counts[stem] ** 2 / global_terms[stem], counts[stem]),
                        reverse=True)[:3]
        titles = [max((word for word in variants if word[:5] == stem), key=variants.get) for stem in ranked]
        title = ", ".join(titles).capitalize() if titles else f"Раздел {number}"
        result.append({"title": title, "start": lines[a]["start"], "end": lines[b - 1]["end"], "first": a})
    return result


def timestamp(seconds):
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def plain_lines(lines):
    for line in lines:
        role = f"Участник {line['speaker']}" if line["speaker"] else "Голос не определён"
        yield f"[{timestamp(line['start'])}] {role}: {line['text']}"
