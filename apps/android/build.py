"""Builds the Android app with the tools in the Android SDK, without Gradle.

    uv run python apps/android/build.py      (`mikey android --app` does it too)

Needs a JDK and the Android SDK (platform 34). The first time, it downloads the offline
speech library and voice model that hear "Hey Mikey", and the program that runs the phone's
own small model (140 MB in all, checked against the sums here).
The app is signed with a key made on this computer and kept in Mikey's home folder: an
update has to carry the same signature as the app it replaces.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from core.config import CONFIG  # noqa: E402

WORK = CONFIG.home / "android-app"
APK = WORK / "mikey.apk"
MAVEN = "https://repo1.maven.org/maven2"
PARTS = {
    "vosk.aar": (f"{MAVEN}/com/alphacephei/vosk-android/0.3.47/vosk-android-0.3.47.aar", "e3b82bb877753569f5e5f007807e4bc6165c34ba04e772d1df93552af0d27ffa"),
    "jna.aar": (f"{MAVEN}/net/java/dev/jna/jna/5.13.0/jna-5.13.0.aar", "3a03daf5a7212201c3a9b44f734dfc9babb3addcb5cbfa639f9f535e887925c0"),
    "model.zip": ("https://alphacephei.com/vosk/models/vosk-model-small-en-in-0.4.zip", "20663dcac4d5cb783a579c54d98339344a688e4ec6e1b4a4b059fd1235454cc7"),
    "engine.tar.gz": ("https://github.com/ggml-org/llama.cpp/releases/download/b13413/llama-b13413-bin-android-arm64.tar.gz", "54bd3170ba8a4de9d290474f4fa5372cefd6f8bf9d838020eb05b2efc29d92a5"),
}
#: Not in the app, which would make every update 1.2 GB: `mikey android --app --brain` puts it on the phone.
BRAIN = "brain.gguf"
PARTS[BRAIN] = ("https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/main/Qwen3.5-2B-Q4_0.gguf", "cd70221bebaee0503e0f6717e174250cd7825aa88438b3aabec9ad55731d9bb1")
#: Android lets an app run only what is named like a library.
ENGINE = {"llama-server": "libllama-server.so"} | {
    n: n for n in ("libllama-server-impl.so", "libllama-common.so", "libllama.so", "libmtmd.so", "libggml.so", "libggml-base.so",
                   "libggml-cpu-android_armv8.0_1.so", "libggml-cpu-android_armv8.2_1.so", "libggml-cpu-android_armv8.2_2.so")}
ABI = "arm64-v8a"
EXE = ".exe" if sys.platform == "win32" else ""


def _sum(file: Path) -> str:
    with open(file, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(name: str) -> Path:
    url, wanted = PARTS[name]
    file = WORK / name
    if not file.exists() or _sum(file) != wanted:
        print(f"downloading {name} ...")
        part = file.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=60) as there, open(part, "wb") as here:
            shutil.copyfileobj(there, here)
        if _sum(part) != wanted:
            part.unlink()
            raise SystemExit(f"{name} is not the file it should be; nothing was built")
        part.replace(file)
    return file


def _java() -> Path:
    places = [Path(os.environ["JAVA_HOME"]) / "bin"] if os.environ.get("JAVA_HOME") else []
    if on_path := shutil.which("javac"):
        places.append(Path(on_path).parent)
    places += sorted(Path("C:/Program Files/Java").glob("jdk*/bin"), reverse=True)
    for place in places:
        # Not the folder of shortcuts some installers put on the PATH, which has only a few.
        if all((place / f"{tool}{EXE}").exists() for tool in ("java", "javac", "keytool")):
            return place
    raise SystemExit("a JDK is needed (17 or newer)")


def _sdk() -> tuple[Path, Path]:
    sdk = Path(os.environ.get("ANDROID_HOME") or Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk")
    jar, tools = sdk / "platforms/android-34/android.jar", sorted((sdk / "build-tools").glob("*"))
    if not jar.exists() or not tools:
        raise SystemExit(f"the Android SDK with platform 34 is needed; looked in {sdk}")
    return jar, tools[-1]


def _run(*command: object) -> None:
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True, errors="replace")
    if done.returncode:
        raise SystemExit(f"{Path(str(command[0])).name} failed:\n{done.stdout[-3000:]}{done.stderr[-3000:]}")


def build() -> Path:
    WORK.mkdir(parents=True, exist_ok=True)
    java, (platform, tools) = _java(), _sdk()
    vosk, jna, model, engine = (fetch(n) for n in PARTS if n != BRAIN)
    out = WORK / "out"
    shutil.rmtree(out, ignore_errors=True)
    assets, classes, dex = out / "assets", out / "classes", out / "dex"
    for folder in (assets, classes, dex):
        folder.mkdir(parents=True)

    jars = []
    for aar in (vosk, jna):
        with zipfile.ZipFile(aar) as z:
            jars.append(out / f"{aar.stem}.jar")
            jars[-1].write_bytes(z.read("classes.jar"))

    # The light and the answer are the web page's own, as plain scripts: a page inside an app has no modules.
    for script in ("reactor.js", "answer.js"):
        module = (ROOT / "apps/web" / script).read_text("utf-8")
        (assets / script).write_text(re.sub(r"^export ", "", module, flags=re.M), encoding="utf-8")
    for page in (HERE / "assets/face.html", HERE / "assets/home.html", ROOT / "apps/web/style.css"):
        shutil.copy(page, assets)
    with zipfile.ZipFile(model) as z:
        for entry in z.infolist():
            inside = Path(*Path(entry.filename).parts[1:])
            if entry.is_dir() or ".." in inside.parts:
                continue
            (assets / "model" / inside).parent.mkdir(parents=True, exist_ok=True)
            (assets / "model" / inside).write_bytes(z.read(entry))

    _run(tools / f"aapt2{EXE}", "compile", "--dir", HERE / "res", "-o", out / "res.zip")
    _run(tools / f"aapt2{EXE}", "link", "-I", platform, "--manifest", HERE / "AndroidManifest.xml",
         "-A", assets, "--java", out / "gen", "-o", out / "bare.apk", out / "res.zip")
    _run(java / f"javac{EXE}", "--release", "11", "-Xlint:-options", "-cp",
         os.pathsep.join(map(str, (platform, *jars))), "-d", classes, *sorted((HERE / "src").rglob("*.java")), *sorted((out / "gen").rglob("*.java")))
    _run(java / f"java{EXE}", "-cp", tools / "lib/d8.jar", "com.android.tools.r8.D8", "--release", "--min-api", "29",
         "--lib", platform, "--output", dex, *sorted(classes.rglob("*.class")), *jars)
    with zipfile.ZipFile(out / "bare.apk", "a", zipfile.ZIP_DEFLATED) as z:
        for d in sorted(dex.glob("*.dex")):
            z.write(d, d.name)
        for aar in (vosk, jna):
            with zipfile.ZipFile(aar) as from_:
                for n in from_.namelist():
                    if n.startswith(f"jni/{ABI}/") and n.endswith(".so"):
                        z.writestr(f"lib/{ABI}/{Path(n).name}", from_.read(n))
        with tarfile.open(engine) as t:
            inside = {Path(m.name).name: m for m in t if m.isfile()}
            for n, named in ENGINE.items():
                z.writestr(f"lib/{ABI}/{named}", t.extractfile(inside[n]).read())  # type: ignore[union-attr]
    _run(tools / f"zipalign{EXE}", "-f", "4", out / "bare.apk", out / "aligned.apk")

    key = WORK / "app.keystore"
    if not key.exists():
        _run(java / f"keytool{EXE}", "-genkeypair", "-keystore", key, "-storepass", "mikey-app", "-alias", "mikey",
             "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000", "-dname", "CN=Mikey")
    _run(java / f"java{EXE}", "-jar", tools / "lib/apksigner.jar", "sign", "--ks", key, "--ks-pass", "pass:mikey-app",
         "--out", APK, out / "aligned.apk")
    shutil.rmtree(out, ignore_errors=True)
    return APK


if __name__ == "__main__":
    print(build())
