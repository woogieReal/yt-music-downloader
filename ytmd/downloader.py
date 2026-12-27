import yt_dlp
from yt_dlp.postprocessor.common import PostProcessor
from typing import Dict, Any
import os
import re
import sys
import shutil

# Adjust PATH on macOS to find homebrew's ffmpeg/ffprobe
if sys.platform == 'darwin':
    extra_paths = ['/opt/homebrew/bin', '/usr/local/bin']
    current_path = os.environ.get('PATH', '')
    paths = current_path.split(os.pathsep)
    path_changed = False
    for p in extra_paths:
        if p not in paths and os.path.exists(p):
            paths.append(p)
            path_changed = True
    if path_changed:
        os.environ['PATH'] = os.pathsep.join(paths)


DEBUG_LOG_PATH = os.path.join('download', 'ytmd_debug.log')


class YdlLogger:
    """
    yt-dlp 로그를 파일(download/ytmd_debug.log)에 전부 기록하고,
    오류/경고는 print_func(TUI 로그 또는 콘솔)로도 출력한다.
    quiet/ignoreerrors 설정 때문에 실패가 조용히 묻히는 것을 방지하기 위함.
    """
    def __init__(self, print_func=None):
        self.print_func = print_func
        os.makedirs(os.path.dirname(DEBUG_LOG_PATH), exist_ok=True)
        self._file = open(DEBUG_LOG_PATH, 'a', encoding='utf-8')
        from datetime import datetime
        self._file.write(f"\n===== {datetime.now().isoformat()} =====\n")
        self._file.flush()

    def _write(self, level: str, msg: str):
        try:
            self._file.write(f"[{level}] {_strip_ansi(msg)}\n")
            self._file.flush()
        except Exception:
            pass

    def debug(self, msg):
        # 진행률 출력은 로그 파일을 불필요하게 키우므로 제외
        if msg.startswith('[download]') and '%' in msg:
            return
        self._write('DEBUG', msg)

    def info(self, msg):
        self._write('INFO', msg)

    def warning(self, msg):
        self._write('WARNING', msg)
        if self.print_func:
            self.print_func(f"[yellow]{_escape(_first_line(msg))}[/yellow]")

    def error(self, msg):
        self._write('ERROR', msg)
        if self.print_func:
            # verbose 모드에서는 traceback이 함께 오므로 화면엔 첫 줄만 표시 (전체는 로그 파일)
            if msg.startswith('Traceback'):
                return
            self.print_func(f"[bold red]{_escape(_first_line(msg))}[/bold red]")

    def close(self):
        try:
            self._file.close()
        except Exception:
            pass


def _strip_ansi(msg) -> str:
    return re.sub(r'\x1b\[[0-9;]*m', '', str(msg))


def _first_line(msg) -> str:
    lines = _strip_ansi(msg).strip().splitlines()
    return lines[0] if lines else ''


def _escape(msg: str) -> str:
    from rich.markup import escape
    return escape(str(msg))


PLAYLIST_COVER_PATTERN = re.compile(r'^0+ - .+\.(jpe?g|png|webp)$', re.IGNORECASE)


def is_playlist_cover_file(filename: str) -> bool:
    """
    플레이리스트 대표 썸네일 파일인지 판별한다.
    yt-dlp는 playlist_index를 전체 트랙 수 자릿수로 0 패딩하므로
    10곡 이상이면 "00 - ...", 100곡 이상이면 "000 - ..." 형태가 된다.
    """
    return bool(PLAYLIST_COVER_PATTERN.match(filename))


class ID3TagPostProcessor(PostProcessor):
    def __init__(self, downloader=None, collector: Dict[str, Any] = None, print_func=None, update_tags_func=None, use_playlist_thumb=False, manual_meta: Dict[str, str] = None, custom_image_path: str = None):
        super().__init__(downloader)
        self.collector = collector
        self.print_func = print_func or __import__('rich').print
        self.update_tags_func = update_tags_func
        self.use_playlist_thumb = use_playlist_thumb
        self.manual_meta = manual_meta or {}
        self.custom_image_path = custom_image_path

    def run(self, info):
        filepath = info.get('filepath')
        if filepath and filepath.endswith('.mp3'):
            from mutagen.easyid3 import EasyID3
            from mutagen.id3 import ID3, APIC, ID3NoHeaderError
            
            # 1. Metadata Extraction (Title, Artist, Album, Year, Track)
            title = info.get('title')
            
            # Manual metadata overrides info dict if provided
            artist = self.manual_meta.get('artist') or info.get('artist')
            album = self.manual_meta.get('album') or info.get('album') or info.get('playlist_title')
            
            track_number = info.get('playlist_index') or info.get('track_number')
            
            # Year logic: manual first, then release_year, then fallback to upload_date (YYYYMMDD)
            year = self.manual_meta.get('year') or info.get('release_year')
            if not year and info.get('upload_date'):
                upload_date = str(info.get('upload_date'))
                if len(upload_date) >= 4:
                    year = upload_date[:4]
            
            # Fallback for Title
            if not title:
                filename = os.path.basename(filepath)
                basename = os.path.splitext(filename)[0]
                title = re.sub(r'^\d+\s*-\s*', '', basename)
            
            try:
                audio = EasyID3(filepath)
            except ID3NoHeaderError:
                import mutagen
                audio = mutagen.File(filepath, easy=True)
                audio.add_tags()
                audio = EasyID3(filepath)
            except Exception as e:
                self.print_func(f"[bold red]Failed to read ID3 tags from {filepath}: {e}[/bold red]")
                return [], info
            
            # Apply Tags
            audio['title'] = title
            if artist:
                audio['artist'] = artist
            if album:
                audio['album'] = album
            if year:
                audio['date'] = str(year)
            if track_number:
                audio['tracknumber'] = str(track_number)
                
            audio.save()
            
            # 2. Album Art Logic (Playlist Cover Override)
            custom_thumb_applied = False
            if self.custom_image_path and os.path.exists(self.custom_image_path) and os.path.isfile(self.custom_image_path):
                try:
                    audio_id3 = ID3(filepath)
                    audio_id3.delall('APIC') # Remove existing track thumbnail
                    with open(self.custom_image_path, 'rb') as img_file:
                        mime = 'image/jpeg' if self.custom_image_path.lower().endswith(('.jpg', '.jpeg')) else 'image/png'
                        audio_id3.add(APIC(
                            encoding=3,
                            mime=mime,
                            type=3,
                            desc=u'Cover',
                            data=img_file.read()
                        ))
                    audio_id3.save(v2_version=3)
                    custom_thumb_applied = True
                except Exception as e:
                    self.print_func(f"[dim red]Failed to apply custom cover to {filepath}: {e}[/dim red]")

            if self.use_playlist_thumb and not custom_thumb_applied:
                parent_dir = os.path.dirname(filepath)
                playlist_thumb = None
                # Look for playlist cover ("0 - ...", "00 - ..." 등) image files in the same directory
                for f in sorted(os.listdir(parent_dir)):
                    if is_playlist_cover_file(f):
                        playlist_thumb = os.path.join(parent_dir, f)
                        break
                
                if playlist_thumb:
                    try:
                        audio_id3 = ID3(filepath)
                        audio_id3.delall('APIC') # Remove existing track thumbnail
                        with open(playlist_thumb, 'rb') as img_file:
                            mime = 'image/jpeg' if playlist_thumb.lower().endswith(('.jpg', '.jpeg')) else 'image/png'
                            audio_id3.add(APIC(
                                encoding=3,
                                mime=mime,
                                type=3,
                                desc=u'Cover',
                                data=img_file.read()
                            ))
                        audio_id3.save(v2_version=3)
                    except Exception as e:
                        self.print_func(f"[dim red]Failed to apply playlist cover to {filepath}: {e}[/dim red]")

            # Applied tags summary for TUI
            tags_dict = {
                "title": title,
                "artist": artist or "",
                "album": album or "",
                "year": str(year) if year else "",
                "track": str(track_number) if track_number else ""
            }
            
            if self.update_tags_func:
                idx = str(track_number) if track_number else "1"
                self.update_tags_func(idx, tags_dict)
            
            # Collect for xattr (if collector provided)
            if self.collector is not None:
                # 재시도 대상 판별을 위해 MP3 생성까지 완료된 영상 ID 기록
                if info.get('id'):
                    self.collector.setdefault('done_ids', set()).add(info['id'])
                if artist:
                    self.collector['artists'].append(artist)
                if year:
                    try:
                        self.collector['years'].append(int(year))
                    except (ValueError, TypeError):
                        pass

        return [], info

def fetch_info(url: str) -> Dict[str, Any]:
    """
    Fetch metadata for a given URL without downloading the content.
    """
    ydl_opts = {
        'extract_flat': True,
        'quiet': True,
        'no_warnings': True,
        'ignoreerrors': True, # Ignore if a video in a playlist is unavailable
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info_dict = ydl.extract_info(url, download=False)
        return info_dict or {}

def get_base_ydl_opts() -> Dict[str, Any]:
    """
    Get the yt-dlp configuration for MP3 192kbps extraction.
    """
    opts = {
        'format': 'bestaudio/best',
        'writethumbnail': True,
        'postprocessors': [
            {
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '192',
            },
            {
                'key': 'EmbedThumbnail',
            }
        ],
        # Template will be set in download_media depending on if it is a playlist or not
        # 'restrictfilenames': True,  # Removes spaces and non-ASCII characters
        'quiet': True,
        'no_warnings': True,
        'ignoreerrors': True, # Skip unavailable videos
        'updatetime': False,
    }
    
    opts.update(get_js_challenge_opts())
        
    return opts


def get_js_challenge_opts() -> Dict[str, Any]:
    """
    YouTube 서명(signature)/n 챌린지 해결을 위한 JS 런타임 및 솔버 스크립트 설정.
    
    yt-dlp는 기본적으로 deno만 활성화하므로, 설치된 다른 런타임(node 등)을
    명시적으로 등록해야 한다. 런타임이 없거나 솔버 스크립트가 없으면
    대부분의 영상에서 "This video is not available" 오류가 발생한다.
    """
    js_runtimes = {}
    # yt-dlp 우선순위 순서: deno > node > quickjs > bun
    for runtime in ('deno', 'node', 'quickjs', 'bun'):
        path = shutil.which(runtime)
        if path:
            js_runtimes[runtime] = {'path': path}
    
    opts: Dict[str, Any] = {
        # yt-dlp-ejs 패키지가 없을 경우 GitHub에서 솔버 스크립트를 받아오도록 허용
        'remote_components': ['ejs:github'],
    }
    if js_runtimes:
        opts['js_runtimes'] = js_runtimes
    return opts


MAX_RETRY_ATTEMPTS = 3


def _retry_failed_items(url: str, info_dict: Dict[str, Any], base_opts: Dict[str, Any], collector: Dict[str, Any], run_ydl, print_func) -> None:
    """
    MP3 생성까지 완료되지 못한 항목만 골라 새 YoutubeDL 인스턴스로 재시도한다.

    YouTube는 간헐적으로 세션(visitor) 단위로 스트림 URL에 403 Forbidden을 반환한다.
    같은 인스턴스는 같은 세션을 계속 사용하므로 플레이리스트 전체가 실패하지만,
    잠시 후 새 인스턴스(새 세션)로 다시 요청하면 대부분 정상 다운로드된다.
    """
    import time

    is_playlist = 'entries' in info_dict
    entries = list(info_dict.get('entries') or []) if is_playlist else [info_dict]
    width = len(str(len(entries)))

    for attempt in range(1, MAX_RETRY_ATTEMPTS + 1):
        done = collector.get('done_ids', set())
        failed = [(idx, e) for idx, e in enumerate(entries, 1) if e and e.get('id') and e['id'] not in done]
        if not failed:
            return

        wait = 5 * attempt
        print_func(f"[bold yellow]{len(failed)}개 항목 다운로드 실패 → {wait}초 후 재시도 ({attempt}/{MAX_RETRY_ATTEMPTS})[/bold yellow]")
        time.sleep(wait)

        opts = dict(base_opts)
        if is_playlist:
            opts['playlist_items'] = ','.join(str(idx) for idx, _ in failed)
            # playlist_items 사용 시 yt-dlp 자동 자릿수 패딩이 달라지므로 첫 시도와 동일한 자릿수로 고정
            # (yt-dlp가 실행 중 outtmpl을 {'default': ...} dict로 정규화하므로 둘 다 처리)
            fix = lambda t: t.replace('%(playlist_index)s', f'%(playlist_index)0{width}d')
            tmpl = opts['outtmpl']
            opts['outtmpl'] = {k: fix(v) for k, v in tmpl.items()} if isinstance(tmpl, dict) else fix(tmpl)
        run_ydl(opts)

    done = collector.get('done_ids', set())
    still_failed = [e for e in entries if e and e.get('id') and e['id'] not in done]
    if still_failed:
        print_func(f"[bold red]최종 실패 {len(still_failed)}개 (자세한 내용: {DEBUG_LOG_PATH})[/bold red]")
        for e in still_failed:
            print_func(f"[red]  - {_escape(e.get('title') or e.get('id'))}[/red]")


def download_media(url: str, info_dict: Dict[str, Any], progress_manager=None, print_func=None, update_tags_func=None, use_playlist_thumb=False, manual_meta: Dict[str, str] = None, custom_image_path: str = None) -> None:
    """
    Download the media using the fetched info dictionary.
    """
    if print_func is None:
        from rich import print as rich_print
        print_func = rich_print
        
    if progress_manager is None:
        from ytmd.ui import DownloadProgressManager
        progress_manager = DownloadProgressManager(info_dict)
    
    ydl_opts = get_base_ydl_opts()
    
    # Set outtmpl dynamically
    if 'entries' in info_dict:
        # Create a folder named after the playlist
        # Strip "Album - " prefix if present (common in YouTube Music albums)
        playlist_title = info_dict.get('title', '%(playlist_title)s')
        if isinstance(playlist_title, str) and playlist_title.startswith('Album - '):
            clean_title = playlist_title[len('Album - '):]
            ydl_opts['outtmpl'] = f'download/{clean_title}/%(playlist_index)s - %(title)s.%(ext)s'
        else:
            ydl_opts['outtmpl'] = 'download/%(playlist_title)s/%(playlist_index)s - %(title)s.%(ext)s'
    else:
        ydl_opts['outtmpl'] = 'download/%(title)s.%(ext)s'
    
    # We will pass progress hooks
    ydl_opts['progress_hooks'] = [progress_manager.yt_dlp_hook]

    # 실패 원인 추적을 위한 로거 (파일 기록 + 오류/경고 화면 출력)
    ydl_logger = YdlLogger(print_func=print_func)
    ydl_opts['logger'] = ydl_logger
    ydl_opts['verbose'] = True
    ydl_opts['no_warnings'] = False
    
    # Collector for playlist-level metadata (xattr)
    collector = {'artists': [], 'years': [], 'done_ids': set()}
    
    local_custom_image_path = None
    is_temp_image = False
    if custom_image_path:
        custom_image_path = custom_image_path.strip().strip("'").strip('"')
        if custom_image_path.startswith('file://'):
            custom_image_path = custom_image_path[7:]
            
        if custom_image_path.startswith('http://') or custom_image_path.startswith('https://'):
            import urllib.request
            import tempfile
            try:
                ext = '.jpg'
                if '.png' in custom_image_path.lower(): ext = '.png'
                elif '.webp' in custom_image_path.lower(): ext = '.webp'
                
                fd, temp_path = tempfile.mkstemp(suffix=ext)
                os.close(fd)
                
                req = urllib.request.Request(custom_image_path, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req) as response, open(temp_path, 'wb') as out_file:
                    out_file.write(response.read())
                    
                def is_valid_image(filepath):
                    with open(filepath, 'rb') as f:
                        header = f.read(12)
                    if header.startswith(b'\xff\xd8\xff'): return True # JPEG
                    if header.startswith(b'\x89PNG\r\n\x1a\n'): return True # PNG
                    if header.startswith(b'GIF8'): return True # GIF
                    if header.startswith(b'RIFF') and len(header) >= 12 and header[8:12] == b'WEBP': return True # WebP
                    return False
                
                if not is_valid_image(temp_path):
                    if print_func: print_func(f"[bold red]오류: 입력한 URL은 유효한 이미지 파일이 아닙니다. (웹페이지 URL 대신 이미지 주소 복사를 사용해주세요)[/bold red]")
                    try:
                        os.remove(temp_path)
                    except:
                        pass
                else:
                    local_custom_image_path = temp_path
                    is_temp_image = True
            except Exception as e:
                if print_func: print_func(f"[red]커스텀 이미지 다운로드 실패: {e}[/red]")
        else:
            local_custom_image_path = custom_image_path.replace('\\ ', ' ')
            
            # WSL Path Conversion for Windows dragged paths
            is_wsl = False
            try:
                with open('/proc/version', 'r') as f:
                    if 'microsoft' in f.read().lower():
                        is_wsl = True
            except:
                pass
            
            import platform
            if is_wsl or 'microsoft' in platform.uname().release.lower():
                import re
                wsl_win_path = local_custom_image_path
                if re.match(r'^/[a-zA-Z]:/', wsl_win_path):
                    wsl_win_path = wsl_win_path[1:]
                
                if re.match(r'^[a-zA-Z]:[/\\]', wsl_win_path):
                    import subprocess
                    win_path = wsl_win_path.replace('/', '\\')
                    try:
                        result = subprocess.run(['wslpath', '-u', win_path], capture_output=True, text=True, check=True)
                        local_custom_image_path = result.stdout.strip()
                    except Exception:
                        pass

            if not os.path.exists(local_custom_image_path) and os.path.exists(custom_image_path):
                local_custom_image_path = custom_image_path

    try:
        with progress_manager:
            def run_ydl(opts):
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.add_post_processor(ID3TagPostProcessor(downloader=ydl, collector=collector, print_func=print_func, update_tags_func=update_tags_func, use_playlist_thumb=use_playlist_thumb, manual_meta=manual_meta, custom_image_path=local_custom_image_path), when='post_process')
                    ydl.download([url])

            run_ydl(ydl_opts)
            _retry_failed_items(url, info_dict, ydl_opts, collector, run_ydl, print_func)
                
        # After download, if it was a playlist, cleanup or update xattr
        if 'entries' in info_dict:
            # Determine destination directory
            playlist_title = info_dict.get('title', 'Unknown')
            if isinstance(playlist_title, str) and playlist_title.startswith('Album - '):
                playlist_title = playlist_title[len('Album - '):]
            
            root_dir = os.path.join('download', playlist_title)
            
            if os.path.isdir(root_dir):
                import subprocess
                import shutil
                
                if local_custom_image_path and os.path.exists(local_custom_image_path):
                    for f in os.listdir(root_dir):
                        if is_playlist_cover_file(f):
                            try:
                                os.remove(os.path.join(root_dir, f))
                            except Exception:
                                pass
                    _, custom_ext = os.path.splitext(local_custom_image_path)
                    if not custom_ext:
                        custom_ext = '.jpg'
                    # 트랙 파일과 같은 자릿수로 맞춤 (예: 14곡이면 "00 - cover.jpg")
                    width = len(str(len(info_dict.get('entries') or [])))
                    dest_path = os.path.join(root_dir, f"{'0' * width} - cover{custom_ext}")
                    try:
                        shutil.copy2(local_custom_image_path, dest_path)
                        if print_func:
                            print_func(f"[bold cyan]  -> 플레이리스트 커버 이미지를 커스텀 이미지로 교체했습니다.[/bold cyan]")
                    except Exception as e:
                        if print_func:
                            print_func(f"[red]Failed to copy custom cover image: {e}[/red]")
                
                
                final_artist = None
                if manual_meta and manual_meta.get('artist'):
                    final_artist = manual_meta['artist']
                elif collector['artists']:
                    # Use the most frequent artist as representative
                    from collections import Counter
                    final_artist = Counter(collector['artists']).most_common(1)[0][0]
                
                final_year = None
                if manual_meta and manual_meta.get('year'):
                    final_year = manual_meta['year']
                elif collector['years']:
                    final_year = str(min(collector['years']))
                
                try:
                    if final_artist:
                        subprocess.run(['xattr', '-w', 'user.artist', final_artist, root_dir], stderr=subprocess.DEVNULL, check=True)
                    if final_year:
                        subprocess.run(['xattr', '-w', 'user.year', final_year, root_dir], stderr=subprocess.DEVNULL, check=True)
                    
                    if final_artist or final_year:
                        print_func(f"[bold cyan]  -> 디렉터리 메타데이터 업데이트: Artist='{final_artist}', Year='{final_year}'[/bold cyan]")
                except Exception:
                    # xattr is not available or not supported on this filesystem
                    pass

    except Exception as e:
        print_func(f"\n[bold red]Fatal Download Error: {e}[/bold red]")
    finally:
        ydl_logger.close()
        if is_temp_image and local_custom_image_path:
            try:
                if os.path.exists(local_custom_image_path):
                    os.remove(local_custom_image_path)
            except:
                pass
