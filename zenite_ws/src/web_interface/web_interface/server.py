"""Backend FastAPI da interface web do Zênite (HTTP + WebSocket).

Um único WebSocket (/ws) por cliente transporta tudo:
  servidor -> cliente : frames JPEG (mensagens binárias) e JSON
      {"type": "pose" | "status" | "goal_ack" | "calibrate_ack" | "error"
               | "robots" | "bluetooth" | "bt_event"}
  cliente -> servidor : JSON
      {"type": "hello", "token": ...}            identifica o navegador
      {"type": "select_robot", "id": n}          escolhe um robô livre
      {"type": "release_robot"}                  devolve o robô
      {"type": "release_all"}                    libera todos (fase de testes)
      {"type": "bt_scan"} | {"type": "bt_connect", "mac": ...}
      {"type": "goal" | "params" | "calibrate" | "reload_homography"}
      {"type": "complete_mission"}               conclui a missão em andamento
  servidor -> cliente (missão): {"type": "mission_ack", "status": 3, ...}

Missões: cada alvo enviado abre uma missão no banco (status 1, andamento) e a
trajetória do robô é gravada em `posicao`. "complete_mission" muda o status
para 3 (concluída), se o robô estiver perto do alvo. Se o usuário trocar de
alvo, de robô ou perder a conexão antes, a missão fica 2 (não concluída).

Multiusuário: cada navegador tem um token; o robô escolhido fica reservado a
ele (ver reservations.py). Alvo (clique) e telemetria valem só para o robô do
usuário. Calibração e parâmetros de imagem são globais e livres para todos.
Sem o bluetooth_node rodando, a interface funciona no modo antigo: um robô só
(ID 0), sem tela de escolha.

Todo o envio ao cliente é feito por uma única task (_stream_to_client), que
drena uma fila asyncio de mensagens JSON e envia o frame/pose mais recentes —
duas tasks nunca escrevem no mesmo WebSocket ao mesmo tempo.
"""

import asyncio
import contextlib
import math
import time
import uuid
from typing import Dict, Optional

from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from . import db
from .auth import build_router, user_from_cookies

from ament_index_python.packages import get_package_share_directory
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .reservations import ReservationManager
from .ros_bridge import RosBridgeNode

STREAM_RATE_HZ = 30.0
HOUSEKEEPING_PERIOD_S = 0.25
LEGACY_ROBOT_ID = 0
POSITION_PERIOD_S = 1.0     # intervalo entre posições gravadas na missão (s)
ARRIVE_TOLERANCE_M = 0.25   # distância máxima ao alvo para concluir (= LEAVE_M do app.js)


class Client:
    def __init__(self, token: str):
        self.user = None   # usuário logado (dict) ou None
        self.token = token
        self.queue: asyncio.Queue = asyncio.Queue()
        # Missão em andamento (None quando não há).
        self.mission_goal = None    # (x, y) do alvo, em metros
        self.mission_robot = None   # robô da missão
        self.mission_id = None      # id em `missoes` (None sem login ou se o banco falhar)
        self.last_saved = 0.0       # último instante (monotonic) em que gravou posição


def create_app(bridge: RosBridgeNode, require_login: bool = True) -> FastAPI:
    share_dir = get_package_share_directory('web_interface')
    reservations = ReservationManager(
        grace_s=bridge.reservation_grace_s, on_stop=bridge.publish_stop)
    clients: Dict[int, Client] = {}
    last_markers = set()
    last_bt_version = -1

    # ------------------------------------------------------------------ #
    # Mensagens para os clientes
    # ------------------------------------------------------------------ #

    def multiuser() -> bool:
        return bridge.has_bluetooth()

    def robots_message(client: Client) -> dict:
        return {'type': 'robots',
                'robots': reservations.view_for(client.token, last_markers)}

    def bluetooth_message() -> dict:
        state, _ = bridge.get_bluetooth()
        state = state or {}
        return {'type': 'bluetooth',
                'scanning': bool(state.get('scanning')),
                'devices': state.get('devices', [])}

    def push_robots():
        if not multiuser():
            return
        for client in clients.values():
            client.queue.put_nowait(robots_message(client))

    def push_all(message: dict):
        for client in clients.values():
            client.queue.put_nowait(message)

    def refresh_from_bluetooth():
        """Reflete no sistema o estado novo do bluetooth_node."""
        nonlocal last_bt_version
        state, version = bridge.get_bluetooth()
        if state is None or version == last_bt_version:
            return
        last_bt_version = version
        reservations.update_robots({
            r['id']: {'name': r.get('label') or r['name'],
                      'bluetooth': r['bluetooth']}
            for r in state.get('robots', [])
        })
        push_all(bluetooth_message())
        push_robots()

    async def housekeeping():
        """Tarefa de fundo: liberações por tempo, marcadores e Bluetooth."""
        nonlocal last_markers
        while True:
            await asyncio.sleep(HOUSEKEEPING_PERIOD_S)
            changed = False

            refresh_from_bluetooth()

            if reservations.tick():
                changed = True

            markers = bridge.visible_markers()
            if markers != last_markers:
                last_markers = markers
                changed = True

            if changed:
                push_robots()

            for evento in bridge.pop_bluetooth_events():
                push_all({'type': 'bt_event', **evento})

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(housekeeping())
        try:
            yield
        finally:
            task.cancel()

    app = FastAPI(title='Zênite — Interface Web', lifespan=lifespan)
    app.mount('/static', StaticFiles(directory=f'{share_dir}/static'), name='static')
    templates = Jinja2Templates(directory=f'{share_dir}/templates')

    db.init_db()  # cria o banco/tabelas se não existirem
    db.encerrar_missoes_abertas()  # missões presas por uma queda anterior -> status 2
    app.include_router(build_router(templates))  # liga /login, /api/...

    @app.get('/', response_class=HTMLResponse)
    async def index(request: Request):
        if require_login and user_from_cookies(request.cookies) is None:
            return RedirectResponse('/login', status_code=303)
        return templates.TemplateResponse(request, 'index.html')
    
    @app.get('/dashboard', response_class=HTMLResponse)
    async def dashboard(request: Request):
        user = user_from_cookies(request.cookies)
        if require_login and user is None:
            return RedirectResponse('/login', status_code=303)
        return templates.TemplateResponse(request, 'dashboard.html', {'usuario': user})

    # Dados do dashboard (lidos pelo static/dashboard.jsx). Cada usuário só vê
    # as próprias missões; sem login (require_login=False) mostra todas.

    @app.get('/api/dashboard/missoes')
    async def api_dashboard_missoes(request: Request):
        user = user_from_cookies(request.cookies)
        if require_login and user is None:
            return JSONResponse({'erro': 'Não autenticado.'}, status_code=401)
        missoes = await run_db(db.listar_missoes, user['id'] if user else None)
        if missoes is None:
            return JSONResponse({'erro': 'Falha ao ler o banco de dados.'},
                                status_code=500)
        return JSONResponse(missoes)

    @app.get('/api/dashboard/missoes/{missao_id}/trajetoria')
    async def api_dashboard_trajetoria(missao_id: int, request: Request):
        user = user_from_cookies(request.cookies)
        if require_login and user is None:
            return JSONResponse({'erro': 'Não autenticado.'}, status_code=401)
        pontos = await run_db(db.trajetoria_missao, missao_id,
                              user['id'] if user else None)
        if pontos is None:
            return JSONResponse({'erro': 'Falha ao ler o banco de dados.'},
                                status_code=500)
        return JSONResponse(pontos)
    

    # ------------------------------------------------------------------ #
    # WebSocket
    # ------------------------------------------------------------------ #

    @app.websocket('/ws')
    async def websocket_endpoint(ws: WebSocket):
        await ws.accept()

        user = user_from_cookies(ws.cookies)
        if require_login and user is None:
            await ws.close(code=4401)          # não autenticado
            return

        conn_id = id(ws)

        client = Client(token=(f'user-{user["id"]}' if user
                               else f'conn-{uuid.uuid4().hex}'))
        client.user = user
        
        reservations.connect(conn_id, client.token)
        clients[conn_id] = client

        client.queue.put_nowait(
            {'type': 'status', 'homography': bridge.converter.ready})
        refresh_from_bluetooth()  # lista de robôs já atualizada para o novo cliente
        if multiuser():
            client.queue.put_nowait(robots_message(client))
            client.queue.put_nowait(bluetooth_message())

        sender = asyncio.create_task(_stream_to_client(ws, client))
        try:
            while True:
                data = await ws.receive_json()
                await _handle_client_message(conn_id, client, data)
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()
            clients.pop(conn_id, None)
            await end_mission(client)  # caiu a conexão: missão não concluída
            if reservations.disconnect(conn_id):
                push_robots()

    def robot_of(client: Client):
        """ID do robô do cliente (None se ainda não escolheu)."""
        if not multiuser():
            return LEGACY_ROBOT_ID
        return reservations.robot_of(client.token)

    # ------------------------------------------------------------------ #
    # Missões
    # ------------------------------------------------------------------ #

    background_tasks: set = set()

    def spawn(coro):
        """Roda uma corrotina em segundo plano, sem travar o streaming."""
        task = asyncio.create_task(coro)
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)

    async def run_db(func, *args):
        """Chama o banco (síncrono) numa thread; devolve None se falhar."""
        try:
            return await asyncio.to_thread(func, *args)
        except Exception as e:
            bridge.get_logger().error(f'Banco de dados: {e}')
            return None

    def clear_mission(client: Client) -> Optional[int]:
        """Esquece a missão do cliente e devolve o id dela (se houver)."""
        mission_id = client.mission_id
        client.mission_goal = None
        client.mission_robot = None
        client.mission_id = None
        return mission_id

    async def end_mission(client: Client):
        """Encerra a missão em andamento como não concluída (status 2)."""
        mission_id = clear_mission(client)
        if mission_id is not None:
            await run_db(db.encerrar_sem_concluir, mission_id)

    async def start_mission(client: Client, robot_id: int, x: float, y: float):
        """Abre a missão do alvo recém-enviado (a anterior vira não concluída)."""
        await end_mission(client)
        client.mission_goal = (x, y)
        client.mission_robot = robot_id
        client.last_saved = 0.0
        if client.user is not None:  # sem login não há usuário para gravar
            client.mission_id = await run_db(
                db.criar_missao, client.user['id'], robot_id, x, y)

    async def _stream_to_client(ws: WebSocket, client: Client):
        """Única task que escreve no WebSocket: fila JSON + frame/pose mais recentes."""
        frame_seq = 0
        pose_seq = 0
        pose_robot = None
        period = 1.0 / STREAM_RATE_HZ
        while True:
            while not client.queue.empty():
                await ws.send_json(client.queue.get_nowait())

            jpeg, frame_seq = bridge.get_frame(frame_seq)
            if jpeg is not None:
                await ws.send_bytes(jpeg)

            robot_id = robot_of(client)
            if robot_id != pose_robot:  # trocou de robô: recomeça a telemetria
                pose_robot, pose_seq = robot_id, 0

            # Perdeu o robô da missão (trocou, liberou, caiu o Bluetooth).
            if (client.mission_goal is not None
                    and robot_id != client.mission_robot):
                mission_id = clear_mission(client)
                if mission_id is not None:
                    spawn(run_db(db.encerrar_sem_concluir, mission_id))

            if robot_id is not None:
                pose, pose_seq = bridge.get_pose(robot_id, pose_seq)
                if pose is not None:
                    await ws.send_json({'type': 'pose', **pose})

                    # Trajetória: grava a posição a cada POSITION_PERIOD_S.
                    now = time.monotonic()
                    if (client.mission_id is not None
                            and robot_id == client.mission_robot
                            and now - client.last_saved >= POSITION_PERIOD_S):
                        client.last_saved = now
                        spawn(run_db(db.registrar_posicao, client.mission_id,
                                     pose['x'], pose['y']))

            await asyncio.sleep(period)

    async def _handle_client_message(conn_id: int, client: Client, data: dict):
        msg_type = data.get('type')
        out = client.queue

        if msg_type == 'hello':
            token = str(data.get('token', ''))[:128]
            # Usuário logado já tem token fixo (user-<id>): ignora o do navegador.
            if client.user is None and token and token != client.token:
                reservations.disconnect(conn_id)
                client.token = token
                reservations.connect(conn_id, token)
                push_robots()
                if multiuser():
                    out.put_nowait(bluetooth_message())
            

        elif msg_type == 'select_robot':
            ok, erro = reservations.select(client.token, int(data.get('id', -1)))
            if not ok:
                out.put_nowait({'type': 'error', 'message': erro})
            push_robots()

        elif msg_type == 'release_robot':
            reservations.release(client.token)
            push_robots()

        elif msg_type == 'release_all':
            reservations.release_all()
            push_robots()

        elif msg_type == 'bt_scan':
            bridge.bluetooth_command({'action': 'scan'})

        elif msg_type == 'bt_connect':
            bridge.bluetooth_command(
                {'action': 'connect', 'mac': str(data.get('mac', ''))})

        elif msg_type == 'goal':
            robot_id = robot_of(client)
            if robot_id is None:
                out.put_nowait({'type': 'error',
                                'message': 'Escolha um robô antes de enviar um alvo.'})
                return
            try:
                ack = bridge.publish_goal(
                    robot_id, float(data['x']), float(data['y']))
            except Exception as e:
                out.put_nowait({'type': 'error', 'message': str(e)})
                return
            out.put_nowait({'type': 'goal_ack', **ack})
            await start_mission(client, robot_id, ack['x'], ack['y'])

        elif msg_type == 'complete_mission':
            robot_id = robot_of(client)
            if robot_id is None or client.mission_goal is None:
                out.put_nowait({'type': 'error',
                                'message': 'Não há missão em andamento.'})
                return
            pose, _ = bridge.get_pose(robot_id, 0)  # pose mais recente
            if pose is None:
                out.put_nowait({'type': 'error',
                                'message': 'Sem a posição do robô.'})
                return
            gx, gy = client.mission_goal
            erro = math.hypot(pose['x'] - gx, pose['y'] - gy)
            if erro > ARRIVE_TOLERANCE_M:
                out.put_nowait({'type': 'error',
                                'message': 'O robô ainda não chegou ao alvo.'})
                return
            mission_id = clear_mission(client)
            saved = None
            if mission_id is not None:
                saved = await run_db(db.concluir_missao, mission_id, erro)
            out.put_nowait({'type': 'mission_ack',
                            'status': db.STATUS_CONCLUIDA,
                            'mission_id': mission_id,
                            'erro_final': erro,
                            'saved': saved is True})

        elif msg_type == 'params':
            bridge.publish_params(
                brightness=float(data.get('brightness', 0.5)),
                saturation=float(data.get('saturation', 0.5)),
                hue=float(data.get('hue', 0.5)),
            )

        elif msg_type == 'calibrate':
            try:
                bridge.calibrate(data['points'])
                out.put_nowait({'type': 'calibrate_ack', 'homography': True})
            except Exception as e:
                out.put_nowait({'type': 'error', 'message': str(e)})

        elif msg_type == 'reload_homography':
            ok = bridge.try_load_homography()
            out.put_nowait({'type': 'status', 'homography': ok})

    return app