"""Docker Engine API Client zur Container-Verwaltung (Neustart & Image-Update) über das Webinterface."""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote, urlencode, urlparse

logger = logging.getLogger(__name__)

DEFAULT_DOCKER_SOCKET = '/var/run/docker.sock'
DOCKER_JOB_STATUS_FILE = 'docker_job_status.json'
_CONTAINER_ID_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$')

_docker_job_lock = threading.Lock()
_active_docker_thread: threading.Thread | None = None


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _job_status_path(instance_path: str) -> str:
    return os.path.join(instance_path, DOCKER_JOB_STATUS_FILE)


def _read_json_file(path: str) -> dict | None:
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json_atomic(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f'{path}.tmp.{os.getpid()}'
    with open(tmp_path, 'w', encoding='utf-8') as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


class _UnixSocketHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection über einen lokalen Unix-Domain-Socket (z. B. /var/run/docker.sock)."""

    def __init__(self, socket_path: str, timeout: int = 30):
        super().__init__('localhost', timeout=timeout)
        self.socket_path = socket_path

    def connect(self) -> None:
        af_unix = getattr(socket, 'AF_UNIX', None)
        if af_unix is None:
            raise OSError('Unix-Sockets werden auf diesem Betriebssystem nicht unterstützt.')
        sock = socket.socket(af_unix, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


def _resolve_docker_endpoint() -> tuple[str, str]:
    """Ermittelt Transport ('unix' oder 'tcp') und Zieladresse aus DOCKER_HOST oder Standard-Socket."""
    raw = (os.environ.get('DOCKER_HOST') or '').strip()
    if not raw:
        return 'unix', DEFAULT_DOCKER_SOCKET
    if raw.startswith('unix://'):
        return 'unix', raw[len('unix://'):] or DEFAULT_DOCKER_SOCKET
    if raw.startswith(('tcp://', 'http://')):
        parsed = urlparse(raw)
        host = parsed.hostname or '127.0.0.1'
        port = parsed.port or 2375
        return 'tcp', f'{host}:{port}'
    return 'unix', raw


def _open_connection(timeout: int = 30) -> http.client.HTTPConnection:
    transport, target = _resolve_docker_endpoint()
    if transport == 'unix':
        return _UnixSocketHTTPConnection(target, timeout=timeout)
    host, _, port_str = target.partition(':')
    return http.client.HTTPConnection(host, int(port_str or '2375'), timeout=timeout)


def _docker_request(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    timeout: int = 30,
    stream_json_lines: bool = False,
) -> tuple[int, object]:
    """Führt einen HTTP-Request gegen die Docker Engine API aus."""
    conn = _open_connection(timeout=timeout)
    try:
        headers: dict[str, str] = {'Host': 'docker'}
        encoded_body: bytes | None = None
        if body is not None:
            encoded_body = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=encoded_body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        text = raw.decode('utf-8', errors='replace') if raw else ''
        if stream_json_lines:
            events: list[dict] = []
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        events.append(item)
                except ValueError:
                    pass
            return resp.status, events
        if text:
            try:
                return resp.status, json.loads(text)
            except ValueError:
                return resp.status, text
        return resp.status, None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def is_in_docker() -> bool:
    return os.path.exists('/.dockerenv') or os.environ.get('PRISMATEAMS_IN_DOCKER') == '1'


def _detect_self_container_id() -> str | None:
    """Versucht die eigene Container-ID zu ermitteln, wenn die App im Docker-Container läuft."""
    if not is_in_docker():
        return None
    for proc_file in ('/proc/self/mountinfo', '/proc/self/cgroup'):
        try:
            with open(proc_file, 'r', encoding='utf-8', errors='replace') as fh:
                content = fh.read()
            match = re.search(r'(?:docker|containers)[/-]([0-9a-f]{64})', content)
            if match:
                return match.group(1)
        except OSError:
            pass
    hostname = (socket.gethostname() or '').strip()
    if re.fullmatch(r'[0-9a-f]{12,64}', hostname):
        return hostname
    return None


def _validate_container_id(container_id: str) -> str:
    cid = (container_id or '').strip()
    if not _CONTAINER_ID_RE.match(cid):
        raise ValueError('Ungültige Container-ID')
    return cid


def _parse_image_ref(image: str) -> tuple[str, str]:
    """Zerlegt einen Image-Namen in (repository, tag)."""
    ref = (image or '').strip()
    if not ref:
        return '', 'latest'
    if '@sha256:' in ref:
        repo, _, digest = ref.partition('@')
        return repo, digest
    last_slash = ref.rfind('/')
    last_colon = ref.rfind(':')
    if last_colon > last_slash:
        return ref[:last_colon], ref[last_colon + 1:] or 'latest'
    return ref, 'latest'


def get_docker_environment() -> dict:
    """Prüft, ob die Docker Engine API erreichbar ist."""
    transport, target = _resolve_docker_endpoint()
    if transport == 'unix':
        if not hasattr(socket, 'AF_UNIX'):
            return {
                'available': False,
                'reason': 'unsupported_os',
                'transport': transport,
                'endpoint': target,
            }
        if not os.path.exists(target):
            return {
                'available': False,
                'reason': 'no_socket',
                'transport': transport,
                'endpoint': target,
            }

    try:
        status, data = _docker_request('GET', '/version', timeout=4)
        if status == 200 and isinstance(data, dict):
            return {
                'available': True,
                'reason': 'ok',
                'transport': transport,
                'endpoint': target,
                'docker_version': data.get('Version', ''),
                'api_version': data.get('ApiVersion', ''),
                'os': data.get('Os', ''),
                'arch': data.get('Arch', ''),
                'self_container_id': _detect_self_container_id(),
            }
        return {
            'available': False,
            'reason': 'unreachable',
            'transport': transport,
            'endpoint': target,
            'error': f'HTTP {status}',
        }
    except PermissionError as exc:
        import getpass
        try:
            proc_user = getpass.getuser()
        except Exception:
            proc_user = 'www-data'
        return {
            'available': False,
            'reason': 'permission_denied',
            'transport': transport,
            'endpoint': target,
            'process_user': proc_user,
            'error': str(exc),
        }
    except OSError as exc:
        return {
            'available': False,
            'reason': 'unreachable',
            'transport': transport,
            'endpoint': target,
            'error': str(exc),
        }


_SIDECAR_KEYWORDS = ('eurooffice', 'onlyoffice', 'documentserver', 'excalidraw', 'hycanvas', 'mirotalk', 'rspamd')


def _is_relevant_sidecar_container(c: dict) -> bool:
    """True, wenn der Container ein relevanter Prismateams-Sidecar ist (ohne DB-/Proxy-Altlasten)."""
    if c.get('state') == 'created':
        return False
    haystack = ' '.join([
        (c.get('name') or '').lower(),
        (c.get('compose_service') or '').lower(),
        (c.get('image') or '').lower(),
    ])
    if 'hycanvas-db' in haystack or 'postgres' in haystack:
        return False
    return any(kw in haystack for kw in _SIDECAR_KEYWORDS)


def list_containers(*, include_all: bool = False) -> tuple[bool, list[dict], str | None]:
    """Listet relevante Docker-Container auf (bei nativer Installation nur Sidecars)."""
    try:
        status, data = _docker_request('GET', '/containers/json?all=1', timeout=10)
    except OSError as exc:
        return False, [], str(exc)

    if status != 200 or not isinstance(data, list):
        msg = data.get('message') if isinstance(data, dict) else f'HTTP {status}'
        return False, [], str(msg)

    in_docker = is_in_docker()
    self_id = _detect_self_container_id()
    containers: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cid = str(item.get('Id') or '')
        names = item.get('Names') or []
        name = str(names[0]).lstrip('/') if names else cid[:12]
        labels = item.get('Labels') or {}
        compose_project = str(labels.get('com.docker.compose.project') or '')
        compose_service = str(labels.get('com.docker.compose.service') or '')
        status_text = str(item.get('Status') or '')
        state = str(item.get('State') or 'unknown').lower()
        health = ''
        if '(healthy)' in status_text.lower():
            health = 'healthy'
        elif '(unhealthy)' in status_text.lower():
            health = 'unhealthy'
        elif '(health: starting)' in status_text.lower():
            health = 'starting'

        is_self = bool(
            self_id
            and (cid == self_id or cid.startswith(self_id) or self_id.startswith(cid[:12]))
        )

        entry = {
            'id': cid,
            'short_id': cid[:12],
            'name': name,
            'image': str(item.get('Image') or ''),
            'image_id': str(item.get('ImageID') or ''),
            'state': state,
            'status': status_text,
            'health': health,
            'compose_project': compose_project,
            'compose_service': compose_service,
            'is_self': is_self,
            'created': item.get('Created') or 0,
        }
        if not include_all and not in_docker and not _is_relevant_sidecar_container(entry):
            continue
        containers.append(entry)

    containers.sort(key=lambda c: (0 if c['is_self'] else 1, c['compose_project'], c['name'].lower()))
    return True, containers, None


def _check_single_container_update(container: dict) -> tuple[str, dict]:
    """Prüft per Docker Distribution-API, ob für das Container-Image ein neuerer Digest existiert."""
    cid = container['id']
    image_ref = (container.get('image') or '').strip()
    if not image_ref:
        return cid, {'update_available': None, 'error': 'no_image'}

    try:
        st_img, img_info = _docker_request('GET', f'/images/{quote(image_ref, safe="")}/json', timeout=8)
        if st_img != 200 or not isinstance(img_info, dict):
            return cid, {'update_available': None, 'error': f'local_http_{st_img}'}

        repo_digests = img_info.get('RepoDigests') or []
        local_digests = {
            str(d).split('@', 1)[1]
            for d in repo_digests
            if '@' in str(d)
        }
        if not local_digests:
            return cid, {'update_available': None, 'error': 'no_local_digest'}

        st_dist, dist_info = _docker_request('GET', f'/distribution/{quote(image_ref, safe="/:")}/json', timeout=12)
        if st_dist != 200 or not isinstance(dist_info, dict):
            return cid, {'update_available': None, 'error': f'remote_http_{st_dist}'}

        remote_digest = str(((dist_info.get('Descriptor') or {}).get('digest')) or '')
        if not remote_digest:
            return cid, {'update_available': None, 'error': 'no_remote_digest'}

        return cid, {
            'update_available': remote_digest not in local_digests,
            'remote_digest': remote_digest,
        }
    except Exception as exc:
        return cid, {'update_available': None, 'error': str(exc)}


def check_container_updates(containers: list[dict] | None = None) -> dict:
    """Prüft für alle übergebenen (oder gelisteten) Container, ob Image-Updates vorliegen."""
    if containers is None:
        ok, containers, err = list_containers()
        if not ok:
            return {'ok': False, 'error': err or 'list_failed', 'updates': {}}

    updates: dict[str, dict] = {}
    if not containers:
        return {'ok': True, 'updates': updates}

    with ThreadPoolExecutor(max_workers=min(4, len(containers))) as pool:
        for cid, info in pool.map(_check_single_container_update, containers):
            updates[cid] = info

    return {'ok': True, 'updates': updates}


def _is_self_container(container_id: str, inspect_data: dict | None = None) -> bool:
    self_id = _detect_self_container_id()
    if not self_id:
        return False
    full_id = str((inspect_data or {}).get('Id') or container_id)
    return bool(full_id == self_id or full_id.startswith(self_id) or self_id.startswith(full_id[:12]))


def restart_container(container_id: str) -> dict:
    """Startet einen einzelnen Docker-Container neu."""
    cid = _validate_container_id(container_id)
    try:
        st_insp, insp = _docker_request('GET', f'/containers/{quote(cid)}/json', timeout=10)
        if st_insp != 200 or not isinstance(insp, dict):
            msg = insp.get('message') if isinstance(insp, dict) else f'HTTP {st_insp}'
            return {'ok': False, 'error': str(msg)}

        name = str(insp.get('Name') or cid[:12]).lstrip('/')
        is_self = _is_self_container(cid, insp)

        if is_self:
            def _delayed_restart() -> None:
                time.sleep(1.0)
                try:
                    _docker_request('POST', f'/containers/{quote(cid)}/restart?t=5', timeout=20)
                except Exception as exc:
                    logger.warning('Self-Container-Neustart fehlgeschlagen: %s', exc)

            threading.Thread(target=_delayed_restart, daemon=True, name='docker-self-restart').start()
            return {'ok': True, 'self_restarting': True, 'name': name, 'message': f'{name} wird neu gestartet...'}

        st, resp = _docker_request('POST', f'/containers/{quote(cid)}/restart?t=10', timeout=45)
        if st in (200, 204):
            return {'ok': True, 'self_restarting': False, 'name': name, 'message': f'{name} neu gestartet.'}
        msg = resp.get('message') if isinstance(resp, dict) else f'HTTP {st}'
        return {'ok': False, 'name': name, 'error': str(msg)}
    except Exception as exc:
        return {'ok': False, 'error': str(exc)}


def _spawn_self_recreate_helper(
    *,
    target_id: str,
    name: str,
    image_ref: str,
    create_payload: dict,
    extra_networks: list[tuple[str, dict]],
    transport_endpoint: str,
) -> tuple[bool, str | None]:
    """Startet einen temporären Helper-Container, um den eigenen App-Container neu zu erstellen."""
    helper_script = (
        "import http.client, json, socket, time, urllib.parse\n"
        "SOCK = " + repr(transport_endpoint) + "\n"
        "TARGET_ID = " + repr(target_id) + "\n"
        "NAME = " + repr(name) + "\n"
        "PAYLOAD = json.loads(" + repr(json.dumps(create_payload)) + ")\n"
        "EXTRA_NETS = json.loads(" + repr(json.dumps(extra_networks)) + ")\n"
        "class U(http.client.HTTPConnection):\n"
        "    def __init__(self): super().__init__('localhost', timeout=60)\n"
        "    def connect(self):\n"
        "        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "        s.settimeout(60); s.connect(SOCK); self.sock = s\n"
        "def req(m, p, b=None):\n"
        "    c = U()\n"
        "    h = {'Host': 'docker'}\n"
        "    d = json.dumps(b).encode() if b is not None else None\n"
        "    if d is not None: h['Content-Type'] = 'application/json'\n"
        "    c.request(m, p, body=d, headers=h)\n"
        "    r = c.getresponse(); raw = r.read(); c.close()\n"
        "    return r.status, (json.loads(raw) if raw else None)\n"
        "time.sleep(2.0)\n"
        "req('POST', f'/containers/{urllib.parse.quote(TARGET_ID)}/stop?t=15')\n"
        "req('DELETE', f'/containers/{urllib.parse.quote(TARGET_ID)}')\n"
        "st, res = req('POST', f'/containers/create?name={urllib.parse.quote(NAME)}', PAYLOAD)\n"
        "if st in (200, 201) and isinstance(res, dict) and res.get('Id'):\n"
        "    nid = res['Id']\n"
        "    for net_name, ep_cfg in EXTRA_NETS:\n"
        "        req('POST', f'/networks/{urllib.parse.quote(net_name)}/connect', {'Container': nid, 'EndpointConfig': ep_cfg})\n"
        "    req('POST', f'/containers/{urllib.parse.quote(nid)}/start')\n"
    )

    helper_payload = {
        'Image': image_ref,
        'Entrypoint': ['python', '-c'],
        'Cmd': [helper_script],
        'HostConfig': {
            'AutoRemove': True,
            'Binds': [f'{transport_endpoint}:{transport_endpoint}'],
        },
    }
    st_c, res_c = _docker_request('POST', '/containers/create', body=helper_payload, timeout=20)
    if st_c not in (200, 201) or not isinstance(res_c, dict) or not res_c.get('Id'):
        msg = res_c.get('message') if isinstance(res_c, dict) else f'HTTP {st_c}'
        return False, f'Helper-Container konnte nicht erstellt werden: {msg}'

    helper_id = res_c['Id']
    st_s, res_s = _docker_request('POST', f'/containers/{quote(helper_id)}/start', timeout=15)
    if st_s not in (200, 204):
        msg = res_s.get('message') if isinstance(res_s, dict) else f'HTTP {st_s}'
        return False, f'Helper-Container konnte nicht gestartet werden: {msg}'
    return True, None


def update_container(container_id: str, *, force: bool = False, on_step=None) -> dict:
    """Lädt das neueste Image für einen Container und erstellt ihn mit identischer Konfiguration neu."""
    cid = _validate_container_id(container_id)

    def _notify(step_key: str, msg: str) -> None:
        if callable(on_step):
            try:
                on_step(step_key, msg)
            except Exception:
                pass

    try:
        st_insp, insp = _docker_request('GET', f'/containers/{quote(cid)}/json', timeout=15)
        if st_insp != 200 or not isinstance(insp, dict):
            msg = insp.get('message') if isinstance(insp, dict) else f'HTTP {st_insp}'
            return {'ok': False, 'error': str(msg)}

        full_id = str(insp.get('Id') or cid)
        name = str(insp.get('Name') or cid[:12]).lstrip('/')
        _notify('prepare', f'Prüfe Container {name}...')
        config = dict(insp.get('Config') or {})
        host_config = dict(insp.get('HostConfig') or {})
        net_settings = insp.get('NetworkSettings') or {}
        networks = dict(net_settings.get('Networks') or {})
        old_image_id = str(insp.get('Image') or '')
        image_ref = str(config.get('Image') or '')
        if not image_ref:
            return {'ok': False, 'name': name, 'error': 'Kein Image-Name am Container hinterlegt.'}

        _notify('pull', f'Lade Image {image_ref} für {name}...')
        repo, tag = _parse_image_ref(image_ref)
        pull_query = urlencode({'fromImage': repo, 'tag': tag})
        st_pull, pull_events = _docker_request(
            'POST',
            f'/images/create?{pull_query}',
            timeout=600,
            stream_json_lines=True,
        )
        if st_pull != 200:
            err_msg = pull_events.get('message') if isinstance(pull_events, dict) else f'HTTP {st_pull}'
            return {'ok': False, 'name': name, 'error': f'Image-Pull fehlgeschlagen: {err_msg}'}

        if isinstance(pull_events, list):
            for ev in pull_events:
                if ev.get('error') or ev.get('errorDetail'):
                    detail = ev.get('error') or (ev.get('errorDetail') or {}).get('message')
                    return {'ok': False, 'name': name, 'error': f'Image-Pull fehlgeschlagen: {detail}'}

        st_img, img_info = _docker_request('GET', f'/images/{quote(image_ref, safe="")}/json', timeout=15)
        new_image_id = str(img_info.get('Id') or '') if (st_img == 200 and isinstance(img_info, dict)) else ''

        if new_image_id and old_image_id and new_image_id == old_image_id and not force:
            return {
                'ok': True,
                'updated': False,
                'self_restarting': False,
                'name': name,
                'image': image_ref,
                'message': f'{name} ist bereits auf dem neuesten Stand.',
            }

        # Container-Konfiguration für Neuerstellung vorbereiten
        config['Image'] = image_ref
        net_items = list(networks.items())
        endpoints_config: dict = {}
        extra_networks: list[tuple[str, dict]] = []
        if net_items:
            primary_name, primary_cfg = net_items[0]
            endpoints_config[primary_name] = primary_cfg
            extra_networks = net_items[1:]

        create_payload: dict = {**config, 'HostConfig': host_config}
        if endpoints_config:
            create_payload['NetworkingConfig'] = {'EndpointsConfig': endpoints_config}

        if _is_self_container(full_id, insp):
            transport, endpoint = _resolve_docker_endpoint()
            if transport != 'unix':
                return {
                    'ok': False,
                    'name': name,
                    'error': 'Selbst-Update über TCP-Docker-Host wird nicht unterstützt. Bitte via Docker Compose aktualisieren.',
                }
            ok_helper, err_helper = _spawn_self_recreate_helper(
                target_id=full_id,
                name=name,
                image_ref=image_ref,
                create_payload=create_payload,
                extra_networks=extra_networks,
                transport_endpoint=endpoint,
            )
            if not ok_helper:
                return {'ok': False, 'name': name, 'error': err_helper}
            return {
                'ok': True,
                'updated': True,
                'self_restarting': True,
                'name': name,
                'image': image_ref,
                'message': f'{name} wird mit neuem Image neu erstellt...',
            }

        # Standard-Container: Stoppen -> Entfernen -> Neu erstellen -> Netzwerke -> Starten
        _notify('recreate', f'Stoppe & erstelle Container {name} neu...')
        was_running = bool((insp.get('State') or {}).get('Running'))
        if was_running:
            st_stop, stop_resp = _docker_request('POST', f'/containers/{quote(full_id)}/stop?t=15', timeout=45)
            if st_stop not in (200, 204, 304):
                msg = stop_resp.get('message') if isinstance(stop_resp, dict) else f'HTTP {st_stop}'
                return {'ok': False, 'name': name, 'error': f'Container konnte nicht gestoppt werden: {msg}'}

        st_del, del_resp = _docker_request('DELETE', f'/containers/{quote(full_id)}', timeout=20)
        if st_del not in (200, 204):
            msg = del_resp.get('message') if isinstance(del_resp, dict) else f'HTTP {st_del}'
            return {'ok': False, 'name': name, 'error': f'Alter Container konnte nicht entfernt werden: {msg}'}

        st_create, create_resp = _docker_request(
            'POST',
            f'/containers/create?name={quote(name)}',
            body=create_payload,
            timeout=30,
        )
        if st_create not in (200, 201) or not isinstance(create_resp, dict) or not create_resp.get('Id'):
            msg = create_resp.get('message') if isinstance(create_resp, dict) else f'HTTP {st_create}'
            return {'ok': False, 'name': name, 'error': f'Container konnte nicht neu erstellt werden: {msg}'}

        new_id = str(create_resp['Id'])
        _notify('start', f'Verbinde Netzwerke & starte Container {name}...')
        for net_name, ep_cfg in extra_networks:
            _docker_request(
                'POST',
                f'/networks/{quote(net_name)}/connect',
                body={'Container': new_id, 'EndpointConfig': ep_cfg},
                timeout=15,
            )

        if was_running:
            st_start, start_resp = _docker_request('POST', f'/containers/{quote(new_id)}/start', timeout=30)
            if st_start not in (200, 204):
                msg = start_resp.get('message') if isinstance(start_resp, dict) else f'HTTP {st_start}'
                return {'ok': False, 'name': name, 'error': f'Neuer Container konnte nicht gestartet werden: {msg}'}

        return {
            'ok': True,
            'updated': True,
            'self_restarting': False,
            'name': name,
            'image': image_ref,
            'new_id': new_id[:12],
            'message': f'{name} erfolgreich aktualisiert.',
        }
    except Exception as exc:
        return {'ok': False, 'error': str(exc)}


def get_docker_job_status(instance_path: str) -> dict:
    """Liest den aktuellen Docker-Job-Status aus instance/docker_job_status.json."""
    data = _read_json_file(_job_status_path(instance_path))
    if not data:
        return {
            'state': 'idle',
            'action': '',
            'step': 'prepare',
            'target_name': '',
            'progress': 0,
            'message': '',
            'error': None,
            'log': [],
            'results': [],
            'self_restarting': False,
        }
    return data


def start_docker_batch_job(
    instance_path: str,
    *,
    action: str,
    force: bool = False,
    container_id: str | None = None,
) -> tuple[bool, str]:
    """Startet ein Update oder einen Neustart für einen einzelnen oder alle Docker-Container."""
    global _active_docker_thread

    if action not in ('update_all', 'restart_all', 'update_one', 'restart_one'):
        return False, 'invalid_action'

    env = get_docker_environment()
    if not env.get('available'):
        return False, str(env.get('reason') or 'unavailable')

    ok_list, containers, err_list = list_containers()
    if not ok_list:
        return False, err_list or 'list_failed'

    if action in ('update_one', 'restart_one'):
        if not container_id:
            return False, 'missing_container_id'
        cid = _validate_container_id(container_id)
        matched = [
            c for c in containers
            if c.get('id') == cid or str(c.get('id') or '').startswith(cid) or c.get('short_id') == cid
        ]
        if not matched:
            st_insp, insp = _docker_request('GET', f'/containers/{quote(cid)}/json', timeout=10)
            if st_insp != 200 or not isinstance(insp, dict):
                return False, 'container_not_found'
            full_id = str(insp.get('Id') or cid)
            matched = [{
                'id': full_id,
                'short_id': full_id[:12],
                'name': str(insp.get('Name') or cid[:12]).lstrip('/'),
                'is_self': _is_self_container(full_id, insp),
            }]
        ordered = matched[:1]
        target_name = str(ordered[0].get('name') or '')
    else:
        if not containers:
            return False, 'no_containers'
        # Nicht-eigene Container zuerst verarbeiten, eigenen Container immer zuletzt
        ordered = [c for c in containers if not c['is_self']] + [c for c in containers if c['is_self']]
        target_name = ''

    with _docker_job_lock:
        if _active_docker_thread is not None and _active_docker_thread.is_alive():
            return False, 'already_running'

        status_path = _job_status_path(instance_path)
        _write_json_atomic(status_path, {
            'state': 'running',
            'action': action,
            'step': 'prepare',
            'target_name': target_name,
            'progress': 5,
            'message': 'Docker-Vorgang wird vorbereitet...',
            'error': None,
            'log': ['Docker-Vorgang gestartet.'],
            'results': [],
            'self_restarting': False,
            'started_at': _utc_iso(),
        })

        thread = threading.Thread(
            target=_run_docker_batch_worker,
            args=(instance_path, action, ordered, force, target_name),
            daemon=True,
            name='docker-batch-worker',
        )
        _active_docker_thread = thread
        thread.start()

    return True, 'started'


def _run_docker_batch_worker(
    instance_path: str,
    action: str,
    containers: list[dict],
    force: bool,
    target_name: str = '',
) -> None:
    status_path = _job_status_path(instance_path)
    log_lines: list[str] = ['Docker-Vorgang gestartet.']
    results: list[dict] = []
    total = max(1, len(containers))

    def _save(
        state: str,
        progress: int,
        message: str,
        *,
        step: str = 'prepare',
        error: str | None = None,
        self_restarting: bool = False,
    ):
        if message:
            log_lines.append(message)
        _write_json_atomic(status_path, {
            'state': state,
            'action': action,
            'step': step,
            'target_name': target_name,
            'progress': progress,
            'message': message,
            'error': error,
            'log': log_lines[-100:],
            'results': results,
            'self_restarting': self_restarting,
            'updated_at': _utc_iso(),
        })

    errors: list[str] = []
    self_restarting = False
    is_restart = action in ('restart_all', 'restart_one')
    step_offsets = {'prepare': 0.1, 'pull': 0.35, 'recreate': 0.72, 'start': 0.9}

    for idx, c in enumerate(containers, start=1):
        name = c['name']
        base_pct = 10 + ((idx - 1) / total) * 80
        span_pct = 80 / total
        prefix = f'({idx}/{total}) ' if total > 1 else ''

        if is_restart:
            _save('running', min(90, int(base_pct + span_pct * 0.3)), f'{prefix}Starte Container {name} neu...', step='start')
            res = restart_container(c['id'])
        else:
            def _on_step(step_key: str, step_msg: str, _base=base_pct, _span=span_pct, _prefix=prefix):
                frac = step_offsets.get(step_key, 0.5)
                pct = min(92, int(_base + _span * frac))
                _save('running', pct, f'{_prefix}{step_msg}', step=step_key)

            res = update_container(c['id'], force=force, on_step=_on_step)

        results.append({'name': name, 'id': c['short_id'], **res})
        if res.get('ok'):
            log_lines.append(res.get('message') or f'{name}: OK')
            if res.get('self_restarting'):
                self_restarting = True
        else:
            err_msg = res.get('error') or 'Unbekannter Fehler'
            errors.append(f'{name}: {err_msg}')
            log_lines.append(f'FEHLER bei {name}: {err_msg}')

    if self_restarting:
        _save(
            'restarting',
            95,
            'Portal-Container wird neu gestartet – Verbindung wird automatisch wiederhergestellt...',
            step='start',
            self_restarting=True,
        )
        return

    if errors:
        _save(
            'error',
            100,
            f'Abgeschlossen mit {len(errors)} Fehler(n).' if total > 1 else errors[0],
            step='recreate' if not is_restart else 'start',
            error='; '.join(errors),
        )
    else:
        done_msg = (
            results[0].get('message') or f'{containers[0]["name"]} erfolgreich aktualisiert.'
            if total == 1 and results
            else f'Alle {total} Container erfolgreich verarbeitet.'
        )
        _save('completed', 100, done_msg, step='done')
