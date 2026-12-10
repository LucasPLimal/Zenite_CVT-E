"""
Banco de dados de usuários do Zênite (MySQL).

Tabelas:
  * usuarios : contas dos usuários (senha armazenada como hash);
  * sessoes  : sessões ativas (somente hash do token);
  * missoes  : missões dos robôs (com status: andamento / não concluída / concluída);
  * posicao  : trajetória do robô durante a missão (x, y e instante).

Configuração por variáveis de ambiente:
  ZENITE_DB_HOST
  ZENITE_DB_PORT
  ZENITE_DB_USER
  ZENITE_DB_PASSWORD
  ZENITE_DB

"""

import hashlib
import hmac
import os
import secrets
import time

import mysql.connector
from mysql.connector import IntegrityError
from contextlib import closing
from typing import Optional


# ---------------------------------------------------------------------- #
# Configurações do banco
# ---------------------------------------------------------------------- #

DB_CONFIG = {
    'host': os.environ.get('ZENITE_DB_HOST', 'localhost'),
    'port': int(os.environ.get('ZENITE_DB_PORT', 3306)),
    'user': os.environ.get('ZENITE_DB_USER', 'zenite'),
    'password': os.environ.get('ZENITE_DB_PASSWORD', 'sua_senha'), #a senha é: "sua_senha" kkkkk
    'database': os.environ.get('ZENITE_DB', 'zenite'),
    'charset': 'utf8mb4',
    'use_unicode': True
}

# Duração da sessão: 7 dias.
SESSAO_DURACAO_S = 7 * 24 * 3600

# Estados possíveis de uma missão (coluna missoes.status).
STATUS_ANDAMENTO = 1
STATUS_NAO_CONCLUIDA = 2
STATUS_CONCLUIDA = 3

# Parâmetros do scrypt.
_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32)


# ---------------------------------------------------------------------- #
# Estrutura das tabelas
# ---------------------------------------------------------------------- #

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS usuarios (
        id          INT AUTO_INCREMENT PRIMARY KEY,
        nome        VARCHAR(150) NOT NULL,
        email       VARCHAR(255) NOT NULL UNIQUE,
        senha_hash  VARCHAR(255) NOT NULL,
        criado_em   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,

    """
    CREATE TABLE IF NOT EXISTS sessoes (
        token_hash  CHAR(64) PRIMARY KEY,
        usuario_id  INT NOT NULL,
        expira_em   BIGINT NOT NULL,

        FOREIGN KEY (usuario_id)
            REFERENCES usuarios(id)
            ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,

    """
    CREATE TABLE IF NOT EXISTS missoes (
        id          INT AUTO_INCREMENT PRIMARY KEY,
        usuario_id  INT NOT NULL,
        robo_id     INT NOT NULL,
        inicio      DATETIME,
        fim         DATETIME,
        destino_x   DOUBLE,
        destino_y   DOUBLE,
        status      TINYINT NOT NULL DEFAULT 1,
        erro_final  DOUBLE,

        FOREIGN KEY (usuario_id)
            REFERENCES usuarios(id),

        CONSTRAINT chk_missoes_status CHECK (status IN (1, 2, 3))
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,

    """
    CREATE TABLE IF NOT EXISTS posicao (
        id          INT AUTO_INCREMENT PRIMARY KEY,
        missao_id   INT NOT NULL,
        instante    DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
        x           DOUBLE NOT NULL,
        y           DOUBLE NOT NULL,

        INDEX idx_posicao_missao_instante (missao_id, instante),

        FOREIGN KEY (missao_id)
            REFERENCES missoes(id)
            ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """
]


def _conectar():
    """Abre uma nova conexão com o servidor MySQL."""
    return mysql.connector.connect(**DB_CONFIG)


def _migrar_chegou_para_status(cursor) -> None:
    """Bancos antigos: troca missoes.chegou por missoes.status.

    Só age se a coluna `chegou` ainda existir, então pode rodar a cada
    inicialização sem efeito colateral. Conversão dos valores antigos:
      chegou = 1    -> 3 (concluída)
      chegou = 0    -> 2 (não concluída)
      chegou = NULL -> 1 (andamento)
    """

    cursor.execute(
        """
        SELECT COUNT(*)
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME = 'missoes'
          AND COLUMN_NAME = 'chegou'
        """
    )

    if cursor.fetchone()[0] == 0:
        return

    cursor.execute(
        """
        UPDATE missoes
        SET chegou = CASE chegou WHEN 1 THEN 3 WHEN 0 THEN 2 ELSE 1 END
        """
    )
    cursor.execute(
        """
        ALTER TABLE missoes
            CHANGE COLUMN chegou status TINYINT NOT NULL DEFAULT 1,
            ADD CONSTRAINT chk_missoes_status CHECK (status IN (1, 2, 3))
        """
    )


def init_db() -> None:
    """Cria as tabelas, caso ainda não existam, e migra bancos antigos."""

    with closing(_conectar()) as conn:
        with closing(conn.cursor()) as cursor:
            for tabela in SCHEMA:
                cursor.execute(tabela)

            _migrar_chegou_para_status(cursor)

        conn.commit()


# ---------------------------------------------------------------------- #
# Senhas
# ---------------------------------------------------------------------- #

def hash_senha(senha: str) -> str:
    """Gera o hash da senha utilizando scrypt e um sal aleatório."""

    sal = secrets.token_bytes(16)

    h = hashlib.scrypt(
        senha.encode('utf-8'),
        salt=sal,
        **_SCRYPT
    )

    return f'scrypt${sal.hex()}${h.hex()}'


def verificar_senha(senha: str, guardado: str) -> bool:
    """Confere a senha digitada com o hash armazenado."""

    try:
        _, sal_hex, h_hex = guardado.split('$')
        sal = bytes.fromhex(sal_hex)
        esperado = bytes.fromhex(h_hex)

    except ValueError:
        return False

    h = hashlib.scrypt(
        senha.encode('utf-8'),
        salt=sal,
        **_SCRYPT
    )

    return hmac.compare_digest(h, esperado)


# ---------------------------------------------------------------------- #
# Usuários
# ---------------------------------------------------------------------- #

def create_user(nome: str, email: str, senha: str) -> int:
    """Cadastra um usuário e devolve seu ID."""

    try:
        with closing(_conectar()) as conn:
            with closing(conn.cursor()) as cursor:

                cursor.execute(
                    """
                    INSERT INTO usuarios (nome, email, senha_hash)
                    VALUES (%s, %s, %s)
                    """,
                    (nome, email, hash_senha(senha))
                )

                usuario_id = cursor.lastrowid

            conn.commit()

        return int(usuario_id)

    except IntegrityError:
        raise ValueError('Este e-mail já está cadastrado.')


def authenticate(email: str, senha: str) -> Optional[dict]:
    """Autentica o usuário e devolve seus dados."""

    with closing(_conectar()) as conn:
        with closing(conn.cursor(dictionary=True)) as cursor:

            cursor.execute(
                """
                SELECT id, nome, email, senha_hash
                FROM usuarios
                WHERE email = %s
                """,
                (email,)
            )

            row = cursor.fetchone()

    if row is None or not verificar_senha(senha, row['senha_hash']):
        return None

    return {
        'id': row['id'],
        'nome': row['nome'],
        'email': row['email']
    }


# ---------------------------------------------------------------------- #
# Sessões (login)
# ---------------------------------------------------------------------- #

def _hash_token(token: str) -> str:
    """Gera SHA-256 do token da sessão."""

    return hashlib.sha256(
        token.encode('utf-8')
    ).hexdigest()


def create_session(usuario_id: int) -> str:
    """Cria uma sessão e devolve o token para o cookie."""

    token = secrets.token_urlsafe(32)
    agora = int(time.time())

    with closing(_conectar()) as conn:
        with closing(conn.cursor()) as cursor:

            # Remove sessões expiradas.
            cursor.execute(
                'DELETE FROM sessoes WHERE expira_em < %s',
                (agora,)
            )

            # Registra a nova sessão.
            cursor.execute(
                """
                INSERT INTO sessoes
                    (token_hash, usuario_id, expira_em)
                VALUES (%s, %s, %s)
                """,
                (
                    _hash_token(token),
                    usuario_id,
                    agora + SESSAO_DURACAO_S
                )
            )

        conn.commit()

    return token


def user_from_session(token: Optional[str]) -> Optional[dict]:
    """Identifica o usuário a partir do token da sessão."""

    if not token:
        return None

    with closing(_conectar()) as conn:
        with closing(conn.cursor(dictionary=True)) as cursor:

            cursor.execute(
                """
                SELECT u.id, u.nome, u.email
                FROM sessoes s
                JOIN usuarios u ON u.id = s.usuario_id
                WHERE s.token_hash = %s
                  AND s.expira_em > %s
                """,
                (
                    _hash_token(token),
                    int(time.time())
                )
            )

            row = cursor.fetchone()

    return dict(row) if row else None


def delete_session(token: Optional[str]) -> None:
    """Encerra a sessão do usuário (logout)."""

    if not token:
        return

    with closing(_conectar()) as conn:
        with closing(conn.cursor()) as cursor:

            cursor.execute(
                'DELETE FROM sessoes WHERE token_hash = %s',
                (_hash_token(token),)
            )

        conn.commit()


# ---------------------------------------------------------------------- #
# Missões e posições
# ---------------------------------------------------------------------- #

def criar_missao(usuario_id: int, robo_id: int,
                 destino_x: float, destino_y: float) -> int:
    """Abre uma missão (status 1, em andamento) e devolve seu ID."""

    with closing(_conectar()) as conn:
        with closing(conn.cursor()) as cursor:

            cursor.execute(
                """
                INSERT INTO missoes
                    (usuario_id, robo_id, inicio, destino_x, destino_y, status)
                VALUES (%s, %s, NOW(), %s, %s, %s)
                """,
                (usuario_id, robo_id, destino_x, destino_y,
                 STATUS_ANDAMENTO)
            )

            missao_id = cursor.lastrowid

        conn.commit()

    return int(missao_id)


def registrar_posicao(missao_id: int, x: float, y: float) -> None:
    """Grava um ponto da trajetória do robô (o instante é o de agora)."""

    with closing(_conectar()) as conn:
        with closing(conn.cursor()) as cursor:

            cursor.execute(
                """
                INSERT INTO posicao (missao_id, x, y)
                VALUES (%s, %s, %s)
                """,
                (missao_id, x, y)
            )

        conn.commit()


def concluir_missao(missao_id: int,
                    erro_final: Optional[float] = None) -> bool:
    """Muda a missão de andamento (1) para concluída (3).

    Devolve True se a missão foi concluída agora; False se ela não existe
    ou já não estava em andamento (evita concluir duas vezes).
    """

    with closing(_conectar()) as conn:
        with closing(conn.cursor()) as cursor:

            cursor.execute(
                """
                UPDATE missoes
                SET status = %s, fim = NOW(), erro_final = %s
                WHERE id = %s AND status = %s
                """,
                (STATUS_CONCLUIDA, erro_final, missao_id,
                 STATUS_ANDAMENTO)
            )

            alterou = cursor.rowcount > 0

        conn.commit()

    return alterou


def encerrar_sem_concluir(missao_id: int) -> bool:
    """Muda a missão de andamento (1) para não concluída (2).

    Usada quando o usuário troca de alvo, troca de robô ou perde a conexão
    antes de concluir. Devolve True se a missão estava em andamento.
    """

    with closing(_conectar()) as conn:
        with closing(conn.cursor()) as cursor:

            cursor.execute(
                """
                UPDATE missoes
                SET status = %s, fim = NOW()
                WHERE id = %s AND status = %s
                """,
                (STATUS_NAO_CONCLUIDA, missao_id, STATUS_ANDAMENTO)
            )

            alterou = cursor.rowcount > 0

        conn.commit()

    return alterou


def encerrar_missoes_abertas(usuario_id: Optional[int] = None) -> int:
    """Marca como não concluídas as missões que ficaram em andamento.

    Sem argumento, vale para todos os usuários (útil ao iniciar o servidor,
    porque uma queda deixa missões presas no status 1). Devolve quantas
    missões foram encerradas.
    """

    sql = """
        UPDATE missoes
        SET status = %s, fim = NOW()
        WHERE status = %s
    """
    params = [STATUS_NAO_CONCLUIDA, STATUS_ANDAMENTO]

    if usuario_id is not None:
        sql += " AND usuario_id = %s"
        params.append(usuario_id)

    with closing(_conectar()) as conn:
        with closing(conn.cursor()) as cursor:
            cursor.execute(sql, tuple(params))
            total = cursor.rowcount

        conn.commit()

    return total


# ---------------------------------------------------------------------- #
# Leitura para o dashboard
# ---------------------------------------------------------------------- #

def listar_missoes(usuario_id: Optional[int] = None) -> list:
    """Missões do usuário (ou de todos, sem argumento), da mais recente à mais antiga."""

    sql = """
        SELECT id, robo_id, inicio, fim, destino_x, destino_y,
               status, erro_final
        FROM missoes
    """
    params: tuple = ()

    if usuario_id is not None:
        sql += " WHERE usuario_id = %s"
        params = (usuario_id,)

    sql += " ORDER BY inicio DESC, id DESC"

    with closing(_conectar()) as conn:
        with closing(conn.cursor(dictionary=True)) as cursor:
            cursor.execute(sql, params)
            linhas = cursor.fetchall()

    for linha in linhas:                       # datas -> texto ISO (JSON)
        for campo in ('inicio', 'fim'):
            if linha[campo] is not None:
                linha[campo] = linha[campo].isoformat()

    return linhas


def trajetoria_missao(missao_id: int,
                      usuario_id: Optional[int] = None) -> list:
    """Posições (x, y, instante) de uma missão, em ordem de tempo.

    Com `usuario_id`, só devolve se a missão for desse usuário.
    """

    sql = """
        SELECT p.x, p.y, p.instante
        FROM posicao p
        JOIN missoes m ON m.id = p.missao_id
        WHERE p.missao_id = %s
    """
    params = [missao_id]

    if usuario_id is not None:
        sql += " AND m.usuario_id = %s"
        params.append(usuario_id)

    sql += " ORDER BY p.instante, p.id"

    with closing(_conectar()) as conn:
        with closing(conn.cursor(dictionary=True)) as cursor:
            cursor.execute(sql, tuple(params))
            linhas = cursor.fetchall()

    for linha in linhas:
        linha['instante'] = linha['instante'].isoformat()

    return linhas