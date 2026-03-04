import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, List, Tuple

import discord
from discord import app_commands

from dotenv import load_dotenv
import os

# pega a pasta onde está o arquivo corada.py
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# monta o caminho completo até o .env
env_path = os.path.join(BASE_DIR, ".env")

# carrega o .env
load_dotenv(env_path)

# pega o TOKEN
TOKEN = os.getenv("TOKEN")

if not TOKEN:
    raise RuntimeError(f"TOKEN não encontrado. Verifique o arquivo: {env_path}")

# =========================
# CONFIG (edite aqui)
# =========================

# (Opcional mas recomendado p/ dev) - sync rápido em um servidor específico
DEV_GUILD_ID = 1476249055129501817  # troque; se não quiser, coloque 0

DB_PATH = "pontuacao.db"

# Pontos ganhos ao enviar desafio
SUBMISSION_POINTS = 20

# Cargos por pontos (maior marco atingido = cargo atual)
# EXEMPLO:
# 300 -> Cargo X
# 600 -> Cargo Y
# 1000 -> Cargo Z
ROLE_THRESHOLDS: List[Tuple[int, int]] = [
    (20, 1478360748714496171),
    (240, 1478360114330210304),   # (pontos, role_id)  <-- troque
    (380, 1478360187571142827),
    (460, 1478360231057559656),
    (540, 1478360274644762748),
    (880, 1478360369889021963),
    (940, 1478360423609925704),
]
# =========================


GITHUB_RE = re.compile(r"^https?://(www\.)?github\.com/[\w.-]+/[\w.-]+(/.*)?$", re.IGNORECASE)


# =========================
# DB
# =========================
def db_init():
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS scores (
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                points   INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
            """
        )

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS guild_config (
                guild_id INTEGER PRIMARY KEY,
                log_channel_id INTEGER
            )
            """
        )

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                github_url TEXT NOT NULL,
                description TEXT,
                status TEXT NOT NULL,              -- PENDING | APPROVED | REJECTED
                created_at TEXT NOT NULL,          -- ISO8601
                log_message_id INTEGER,
                points_awarded INTEGER NOT NULL DEFAULT 0,
                points_reverted INTEGER NOT NULL DEFAULT 0
            )
            """
        )

        con.commit()


def set_log_channel(guild_id: int, channel_id: int):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            """
            INSERT INTO guild_config (guild_id, log_channel_id)
            VALUES (?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                log_channel_id = excluded.log_channel_id
            """,
            (guild_id, channel_id),
        )
        con.commit()


def get_log_channel(guild_id: int) -> Optional[int]:
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute("SELECT log_channel_id FROM guild_config WHERE guild_id = ?", (guild_id,))
        row = cur.fetchone()
        return int(row[0]) if row and row[0] else None


def add_points(guild_id: int, user_id: int, amount: int) -> int:
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            """
            INSERT INTO scores (guild_id, user_id, points)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                points = points + excluded.points
            """,
            (guild_id, user_id, amount),
        )
        cur.execute(
            "SELECT points FROM scores WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        total = int(cur.fetchone()[0])
        con.commit()
        return total


def get_points(guild_id: int, user_id: int) -> int:
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            "SELECT points FROM scores WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0


def get_top(guild_id: int, limit: int = 10) -> List[Tuple[int, int]]:
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            """
            SELECT user_id, points
            FROM scores
            WHERE guild_id = ?
            ORDER BY points DESC, user_id ASC
            LIMIT ?
            """,
            (guild_id, limit),
        )
        return [(int(uid), int(pts)) for (uid, pts) in cur.fetchall()]


def get_user_rank(guild_id: int, user_id: int) -> Tuple[int, int]:
    points = get_points(guild_id, user_id)
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM scores WHERE guild_id = ? AND points > ?",
            (guild_id, points),
        )
        above = int(cur.fetchone()[0])
        return above + 1, points


def create_submission(
    guild_id: int,
    user_id: int,
    github_url: str,
    description: Optional[str],
    points_awarded: int,
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            """
            INSERT INTO submissions
                (guild_id, user_id, github_url, description, status, created_at, points_awarded)
            VALUES
                (?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (guild_id, user_id, github_url, description, now, points_awarded),
        )
        submission_id = int(cur.lastrowid)
        con.commit()
        return submission_id


def set_submission_log_message(submission_id: int, message_id: int):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            "UPDATE submissions SET log_message_id = ? WHERE id = ?",
            (message_id, submission_id),
        )
        con.commit()


@dataclass
class Submission:
    id: int
    guild_id: int
    user_id: int
    github_url: str
    description: Optional[str]
    status: str
    points_awarded: int
    points_reverted: int


def get_submission(submission_id: int) -> Optional[Submission]:
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            """
            SELECT id, guild_id, user_id, github_url, description, status, points_awarded, points_reverted
            FROM submissions
            WHERE id = ?
            """,
            (submission_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return Submission(
            id=int(row[0]),
            guild_id=int(row[1]),
            user_id=int(row[2]),
            github_url=str(row[3]),
            description=row[4],
            status=str(row[5]),
            points_awarded=int(row[6]),
            points_reverted=int(row[7]),
        )


def update_submission_status(submission_id: int, status: str):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            "UPDATE submissions SET status = ? WHERE id = ?",
            (status, submission_id),
        )
        con.commit()


def mark_points_reverted(submission_id: int, reverted: int = 1):
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            "UPDATE submissions SET points_reverted = ? WHERE id = ?",
            (reverted, submission_id),
        )
        con.commit()


# =========================
# Roles logic
# =========================
def desired_role_id(points: int) -> Optional[int]:
    # maior threshold atingido
    best = None
    for threshold, role_id in sorted(ROLE_THRESHOLDS, key=lambda x: x[0]):
        if points >= threshold:
            best = role_id
    return best


async def sync_ranking_roles(member: discord.Member, points: int):
    if not ROLE_THRESHOLDS:
        return

    guild = member.guild
    target_role_id = desired_role_id(points)
    ranking_role_ids = {role_id for _, role_id in ROLE_THRESHOLDS}

    target_role = guild.get_role(target_role_id) if target_role_id else None

    to_remove = []
    for r in member.roles:
        if r.id in ranking_role_ids and (not target_role or r.id != target_role.id):
            to_remove.append(r)

    to_add = []
    if target_role and target_role not in member.roles:
        to_add.append(target_role)

    # Evita chamadas desnecessárias
    if to_remove:
        await member.remove_roles(*to_remove, reason="Atualização de ranking por pontos")
    if to_add:
        await member.add_roles(*to_add, reason="Atualização de ranking por pontos")


# =========================
# Bot
# =========================
def is_staff(interaction: discord.Interaction) -> bool:
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    perms = interaction.user.guild_permissions
    return perms.administrator or perms.manage_guild


class MyClient(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        # Sync rápido pra dev guild (opcional)
        if DEV_GUILD_ID and DEV_GUILD_ID != 0:
            guild = discord.Object(id=DEV_GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            # Se não tiver DEV_GUILD_ID, você pode fazer sync global
            # (pode demorar a propagar)
            await self.tree.sync()


db_init()
client = MyClient()


@client.event
async def on_ready():
    print(f"Logado como {client.user} (ID: {client.user.id})")


# -------- Config --------
@client.tree.command(name="config_log_channel", description="Define o canal onde os desafios enviados serão logados (staff).")
@app_commands.describe(canal="Canal de log")
async def config_log_channel(interaction: discord.Interaction, canal: discord.TextChannel):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
    if not is_staff(interaction):
        await interaction.response.send_message("Sem permissão (Admin ou Gerenciar Servidor).", ephemeral=True)
        return

    set_log_channel(interaction.guild.id, canal.id)
    await interaction.response.send_message(f"✅ Canal de log definido para {canal.mention}.", ephemeral=True)


# -------- Enviar desafio --------
@client.tree.command(name="enviar_desafio", description="Envia um desafio (GitHub) para revisão e ganha 20 pontos imediatamente.")
@app_commands.describe(link="Link do GitHub (repo/PR)", descricao="Opcional: descreva o que fez")
async def enviar_desafio(interaction: discord.Interaction, link: str, descricao: Optional[str] = None):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return

    if not GITHUB_RE.match(link.strip()):
        await interaction.response.send_message(
            "❌ Link inválido. Envie um link do GitHub (ex.: https://github.com/owner/repo ...).",
            ephemeral=True,
        )
        return

    log_channel_id = get_log_channel(interaction.guild.id)
    if not log_channel_id:
        await interaction.response.send_message(
            "❌ Canal de log não configurado. Peça pra staff usar /config_log_channel.",
            ephemeral=True,
        )
        return

    # 1) dá pontos imediatamente
    new_total = add_points(interaction.guild.id, interaction.user.id, SUBMISSION_POINTS)

    # 2) cria submission no banco
    submission_id = create_submission(
        interaction.guild.id,
        interaction.user.id,
        link.strip(),
        descricao,
        points_awarded=SUBMISSION_POINTS,
    )

    # 3) tenta aplicar cargos
    if isinstance(interaction.user, discord.Member):
        try:
            await sync_ranking_roles(interaction.user, new_total)
        except discord.Forbidden:
            # sem permissão/hierarquia — não bloqueia o fluxo
            pass

    # 4) manda pro canal de log
    log_channel = interaction.guild.get_channel(log_channel_id)
    if not isinstance(log_channel, discord.TextChannel):
        await interaction.response.send_message(
            "❌ O canal de log configurado não existe ou não é um canal de texto.",
            ephemeral=True,
        )
        return

    embed = discord.Embed(
        title="🧪 Novo desafio enviado (PENDENTE)",
        description=f"**ID:** `{submission_id}`\n**Autor:** {interaction.user.mention}\n**Link:** {link.strip()}",
        timestamp=datetime.now(timezone.utc),
    )
    if descricao:
        embed.add_field(name="Descrição", value=descricao[:1024], inline=False)

    embed.add_field(
        name="Ações da staff",
        value=(
            f"✅ Aprovar: `/aprovar_desafio id:{submission_id}`\n"
            f"❌ Rejeitar (remove {SUBMISSION_POINTS} pts): `/rejeitar_desafio id:{submission_id} motivo:<opcional>`"
        ),
        inline=False,
    )

    msg = await log_channel.send(embed=embed)
    set_submission_log_message(submission_id, msg.id)

    await interaction.response.send_message(
        f"✅ Enviado para revisão e você ganhou **+{SUBMISSION_POINTS}** pontos! (Total: **{new_total}**) \n"
        f"ID do envio: `{submission_id}`",
        ephemeral=True,
    )


# -------- Aprovar/Rejeitar --------
@client.tree.command(name="aprovar_desafio", description="Marca um envio como aprovado (staff).")
@app_commands.describe(id="ID do envio", bonus="Opcional: bônus de pontos além dos 20 iniciais")
async def aprovar_desafio(interaction: discord.Interaction, id: int, bonus: app_commands.Range[int, 0, 1000] = 0):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
    if not is_staff(interaction):
        await interaction.response.send_message("Sem permissão (Admin ou Gerenciar Servidor).", ephemeral=True)
        return

    sub = get_submission(id)
    if not sub or sub.guild_id != interaction.guild.id:
        await interaction.response.send_message("❌ ID não encontrado neste servidor.", ephemeral=True)
        return

    if sub.status == "APPROVED":
        await interaction.response.send_message("ℹ️ Esse envio já está aprovado.", ephemeral=True)
        return
    if sub.status == "REJECTED":
        await interaction.response.send_message("ℹ️ Esse envio já foi rejeitado.", ephemeral=True)
        return

    update_submission_status(id, "APPROVED")

    added_total = None
    if bonus and bonus > 0:
        added_total = add_points(interaction.guild.id, sub.user_id, int(bonus))

        member = interaction.guild.get_member(sub.user_id)
        if member:
            try:
                await sync_ranking_roles(member, added_total)
            except discord.Forbidden:
                pass

    if added_total is None:
        await interaction.response.send_message(f"✅ Envio `{id}` aprovado.", ephemeral=True)
    else:
        await interaction.response.send_message(
            f"✅ Envio `{id}` aprovado. Bônus: **+{bonus}** (novo total: **{added_total}**).",
            ephemeral=True,
        )


@client.tree.command(name="rejeitar_desafio", description="Rejeita um envio e remove os 20 pontos (staff).")
@app_commands.describe(id="ID do envio", motivo="Opcional: motivo da rejeição")
async def rejeitar_desafio(interaction: discord.Interaction, id: int, motivo: Optional[str] = None):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
    if not is_staff(interaction):
        await interaction.response.send_message("Sem permissão (Admin ou Gerenciar Servidor).", ephemeral=True)
        return

    sub = get_submission(id)
    if not sub or sub.guild_id != interaction.guild.id:
        await interaction.response.send_message("❌ ID não encontrado neste servidor.", ephemeral=True)
        return

    if sub.status == "REJECTED":
        await interaction.response.send_message("ℹ️ Esse envio já foi rejeitado.", ephemeral=True)
        return

    # Se estava aprovado, você pode decidir se permite rejeitar depois.
    # Aqui: permitimos rejeitar mesmo se aprovado, mas só revertemos pontos se ainda não foram revertidos.
    update_submission_status(id, "REJECTED")

    reverted = False
    new_total = None

    if sub.points_awarded > 0 and sub.points_reverted == 0:
        new_total = add_points(interaction.guild.id, sub.user_id, -sub.points_awarded)
        mark_points_reverted(id, 1)
        reverted = True

        member = interaction.guild.get_member(sub.user_id)
        if member:
            try:
                await sync_ranking_roles(member, new_total)
            except discord.Forbidden:
                pass

    texto = f"❌ Envio `{id}` rejeitado."
    if reverted:
        texto += f" Pontos revertidos: **-{sub.points_awarded}** (novo total: **{new_total}**)."
    else:
        texto += " (Pontos já tinham sido revertidos ou não havia pontos a reverter.)"

    if motivo:
        texto += f"\n📝 Motivo: {motivo}"

    await interaction.response.send_message(texto, ephemeral=True)


# -------- Ranking --------
@client.tree.command(name="rank", description="Mostra o top do ranking do servidor.")
@app_commands.describe(limite="Quantas pessoas mostrar (3 a 25)")
async def rank(interaction: discord.Interaction, limite: app_commands.Range[int, 3, 25] = 10):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return

    top = get_top(interaction.guild.id, int(limite))
    if not top:
        await interaction.response.send_message("Ainda não tem ninguém no ranking. 🙂")
        return

    linhas = []
    for i, (uid, pts) in enumerate(top, start=1):
        linhas.append(f"**#{i}** <@{uid}> — **{pts}** pts")

    embed = discord.Embed(title="🏆 Ranking de Desafios", description="\n".join(linhas))
    await interaction.response.send_message(embed=embed)


@client.tree.command(name="meu_rank", description="Mostra sua posição e pontos.")
async def meu_rank(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return

    pos, pts = get_user_rank(interaction.guild.id, interaction.user.id)
    await interaction.response.send_message(f"📌 Você está em **#{pos}** com **{pts}** ponto(s).", ephemeral=True)


client.run(TOKEN)