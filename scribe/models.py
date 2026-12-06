import hashlib
import shutil
import sys
import tarfile
from urllib.request import urlopen

from . import config, storage, transcript

GIGAAM_CDN = "https://cdn.chatwm.opensmodel.sberdevices.ru/GigaAM/"
SHERPA_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"


def remove_partial_downloads():
    for folder in ("gigaam", "speakers"):
        for path in (config.MODELS / folder).glob("*.part"):
            path.unlink(missing_ok=True)


def fetch(path, url, md5=None):
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    try:
        with urlopen(url, timeout=60) as response, temporary.open("wb") as target:
            shutil.copyfileobj(response, target, 1024**2)
        if md5:
            with temporary.open("rb") as source:
                if hashlib.file_digest(source, "md5").hexdigest() != md5:
                    raise ValueError(f"Invalid model checksum: {path.name}")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def recognizer():
    import gigaam
    import torch

    torch.set_num_threads(config.THREADS)
    folder = config.MODELS / "gigaam"
    artifacts = {
        "v4_rnnt.ckpt": "af1027b4fa8b306c7aa1974e4b740fe0",
        "vad.ckpt": "de4f63d34555b07278c7e3022e2b4b7f",
        "v4_rnnt_e2e_tokenizer.model": None,
        "v4_rnnt_raw_tokenizer.model": None,
    }
    for name, md5 in artifacts.items():
        fetch(folder / name, GIGAAM_CDN + name, md5)
    return gigaam.load_model("v4_rnnt", device="cpu", download_root=str(folder)), folder / "vad.ckpt"


def diarizer():
    import sherpa_onnx as sherpa

    folder = config.MODELS / "speakers"
    package = "sherpa-onnx-pyannote-segmentation-3-0"
    segmenter = folder / "segmentation.onnx"
    if not segmenter.is_file():
        archive = folder / (package + ".tar.bz2")
        fetch(archive, SHERPA_RELEASES + "speaker-segmentation-models/" + archive.name)
        temporary = segmenter.with_suffix(".part")
        try:
            with tarfile.open(archive, "r:bz2") as bundle:
                member = bundle.getmember(package + "/model.onnx")
                if not member.isfile():
                    raise ValueError("Invalid segmentation model archive")
                with bundle.extractfile(member) as source, temporary.open("wb") as target:
                    shutil.copyfileobj(source, target)
            temporary.replace(segmenter)
        finally:
            temporary.unlink(missing_ok=True)
            archive.unlink(missing_ok=True)
    embedding = folder / "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
    fetch(embedding, SHERPA_RELEASES + "speaker-recongition-models/" + embedding.name)
    settings = sherpa.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(segmenter)),
            num_threads=config.THREADS,
        ),
        embedding=sherpa.SpeakerEmbeddingExtractorConfig(model=str(embedding), num_threads=config.THREADS),
        clustering=sherpa.FastClusteringConfig(num_clusters=-1, threshold=0.5),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    if not settings.validate():
        raise RuntimeError("Invalid diarization configuration")
    return sherpa.OfflineSpeakerDiarization(settings)


def process(wav, seconds, progress):
    import soundfile

    progress("Подготовка GigaAM v4", None)
    model, vad_path = recognizer()
    progress("Распознавание речи · GigaAM v4", None)
    segments = model.transcribe_longform(str(wav), word_timestamps=True, fr_batch_size=4,
                                         vad_batch_size=4, vad_model_path=str(vad_path))["e2e"].segments
    voices = []
    if any(segment.text.strip() for segment in segments):
        progress("Подготовка модели разделения голосов", None)
        detector = diarizer()
        samples, rate = soundfile.read(wav, dtype="float32")
        if rate != detector.sample_rate:
            raise RuntimeError("Unexpected diarization sample rate")
        last_percent = -1

        def report(done, total):
            nonlocal last_percent
            percent = 55 + int(38 * done / max(total, 1))
            if percent != last_percent:
                progress("Разделение голосов", percent)
                last_percent = percent
            return 0

        progress("Разделение голосов", 55)
        voices = detector.process(samples, callback=report).sort_by_start_time()
    progress("Разделение на темы", 96)
    lines = transcript.utterances(segments, voices, seconds)
    return {"utterances": lines, "topics": transcript.topics(lines)}


def main(record_id, duration):
    row = storage.get(record_id)

    def progress(phase, percent):
        storage.progress(record_id, phase, percent)

    result = process(storage.directory(row) / "work.wav", float(duration), progress)
    storage.write_result(row, result)


if __name__ == "__main__":
    main(*sys.argv[1:])
