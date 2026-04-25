#!/usr/bin/env python3
"""
Music Library Organizer
Organizes music files into folders using Gemini safely (no function-call errors)
"""

import os
import json
import re
import shutil
import logging
import time
from pathlib import Path
from datetime import datetime
from typing import Dict, Optional

from dotenv import load_dotenv
import google.generativeai as genai
from google.generativeai.types import GenerationConfig
from mutagen import File
from mutagen.id3 import ID3, TIT2, TPE1, TALB, TDRC, TCON, APIC
from mutagen.mp4 import MP4, MP4Cover
import requests

load_dotenv()

# Logging
logs_dir = Path('logs')
logs_dir.mkdir(exist_ok=True)
log_filename = logs_dir / f"music_organizer_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.FileHandler(log_filename), logging.StreamHandler()]
)
logger = logging.getLogger(__name__)


class MusicOrganizer:
    def __init__(self, source_dir: str, dest_dir: str, gemini_api_key: str):
        self.source_dir = Path(source_dir)
        self.dest_dir = Path(dest_dir)
        self.unknown_dir = self.dest_dir / "unknown"

        genai.configure(api_key=gemini_api_key)

        # ✅ Stable model, JSON forced
        self.model = genai.GenerativeModel(
            "gemini-3-pro-preview",
            generation_config=GenerationConfig(
                temperature=0.4,
                max_output_tokens=2048,
                response_mime_type="application/json"
            )
        )

        self.api_delay = 30  # KEEP 30s delay
        self.last_api_call = 0

        self.supported_formats = {'.mp3', '.m4a', '.flac', '.wav', '.ogg'}

    def sanitize_folder_name(self, name: str) -> str:
        name = re.sub(r'[^\w\s-]', '', name)
        name = re.sub(r'[-\s]+', '_', name)
        return name.lower().strip('_')

    def sanitize_filename(self, filename: str) -> str:
        name, ext = os.path.splitext(filename)
        name = re.sub(r'[^\w\s-]', '', name)
        name = re.sub(r'[-\s]+', '_', name)
        return f"{name.lower().strip('_')}{ext.lower()}"

    def get_existing_metadata(self, file_path: Path) -> Dict[str, str]:
        metadata = {}
        try:
            audio = File(file_path)
            if audio and audio.tags:
                for key in ['title', 'artist', 'album']:
                    if key in audio.tags:
                        metadata[key] = str(audio.tags[key][0])
        except:
            pass
        return metadata

    # 🚀 SAFE GEMINI CALL
    def search_with_gemini(self, file_path: Path, existing_metadata: Dict[str, str]) -> Optional[Dict]:
        # Rate limit
        wait = self.api_delay - (time.time() - self.last_api_call)
        if wait > 0:
            logger.info(f"Rate limiting: waiting {wait:.1f} seconds...")
            time.sleep(wait)

        query = existing_metadata.get('title') or file_path.stem

        prompt = f"""
Identify this song and return metadata.

Song info: "{query}"

Return ONLY valid JSON:
{{
    "song_title": "",
    "artist": "",
    "movie_or_album": "",
    "year": "",
    "genre": "",
    "language": "",
    "is_movie_song": true,
    "album_art_url": "",
    "confidence": "high/medium/low"
}}
"""

        try:
            response = self.model.generate_content(prompt)
            self.last_api_call = time.time()

            if not response.candidates:
                return None

            parts = response.candidates[0].content.parts
            if not parts:
                return None

            text = "".join(p.text for p in parts if hasattr(p, "text") and p.text)

            if not text.strip():
                return None

            result = json.loads(text)

            # Validate essential fields
            if not all(k in result for k in ["song_title", "artist", "movie_or_album"]):
                return None

            logger.info(f"Gemini result: {result}")
            return result

        except Exception as e:
            logger.error(f"Gemini failed: {e}")
            return None

    def download_album_art(self, url: str):
        try:
            r = requests.get(url, timeout=10)
            if r.status_code == 200:
                return r.content
        except:
            pass
        return None

    def update_metadata(self, file_path: Path, metadata: Dict):
        ext = file_path.suffix.lower()

        if ext == '.mp3':
            try:
                audio = ID3(file_path)
            except:
                audio = ID3()

            audio['TIT2'] = TIT2(encoding=3, text=metadata['song_title'])
            audio['TPE1'] = TPE1(encoding=3, text=metadata['artist'])
            audio['TALB'] = TALB(encoding=3, text=metadata['movie_or_album'])

            if metadata.get('year'):
                audio['TDRC'] = TDRC(encoding=3, text=str(metadata['year']))
            if metadata.get('genre'):
                audio['TCON'] = TCON(encoding=3, text=metadata['genre'])

            if metadata.get('album_art_url'):
                art = self.download_album_art(metadata['album_art_url'])
                if art:
                    audio['APIC'] = APIC(encoding=3, mime='image/jpeg', type=3, desc='Cover', data=art)

            audio.save(file_path)

        elif ext == '.m4a':
            audio = MP4(file_path)
            audio['\xa9nam'] = metadata['song_title']
            audio['\xa9ART'] = metadata['artist']
            audio['\xa9alb'] = metadata['movie_or_album']
            audio.save()

    def process_file(self, file_path: Path):
        logger.info(f"Processing: {file_path.name}")

        meta = self.get_existing_metadata(file_path)
        result = self.search_with_gemini(file_path, meta)

        if result and result.get("confidence") != "low":
            folder = self.dest_dir / self.sanitize_folder_name(result['movie_or_album'])
            self.update_metadata(file_path, result)
            new_name = self.sanitize_filename(result['song_title'] + file_path.suffix)
        else:
            folder = self.unknown_dir
            new_name = self.sanitize_filename(file_path.name)

        folder.mkdir(parents=True, exist_ok=True)
        shutil.move(file_path, folder / new_name)
        logger.info(f"Moved → {folder / new_name}")
        print(f"==========================================================================================")

    def organize(self):
        files = [f for f in self.source_dir.iterdir() if f.suffix.lower() in self.supported_formats]
        logger.info(f"Found {len(files)} files")

        for f in files:
            self.process_file(f)


def main():
    source = os.getenv('SOURCE_DIR', './music_source')
    dest = os.getenv('DEST_DIR', './music_organized')
    key = os.getenv('GEMINI_API_KEY')

    if not key:
        logger.error("Missing GEMINI_API_KEY")
        return

    MusicOrganizer(source, dest, key).organize()


if __name__ == "__main__":
    main()
