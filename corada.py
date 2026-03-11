"""
Bot de Desafios Discord - Versão Completa
Features:
- Sistema de categorias de dificuldade
- Conquistas e badges
- Streak de atividades
- Anti-spam
- Botões interativos
- Logs profissionais
- Cache de performance
- Dashboard de estatísticas
- Eventos especiais
- E muito mais!
"""

import re
import sqlite3
import logging
import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Tuple, Dict, Any
from collections import defaultdict, deque
from functools import lru_cache
import time
import aiohttp
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ui import Button, View, Modal, TextInput

from dotenv import load_dotenv
import os

# =========================
# CONFIGURAÇÃO DE LOGS
# =========================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('bot.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger('desafios_bot')

# =========================
# CARREGAR VARIÁVEIS DE AMBIENTE
# =========================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
env_path = os.path.join(BASE_DIR, ".env")
load_dotenv(env_path)

TOKEN = os.getenv("TOKEN")
if not TOKEN:
    raise RuntimeError(f"TOKEN não encontrado. Verifique o arquivo: {env_path}")

# =========================
# CONFIGURAÇÕES
# =========================
DEV_GUILD_ID = 1476249055129501817  # ID do servidor de desenvolvimento
DB_PATH = "pontuacao.db"
BACKUP_CHANNEL_ID = None  # ID do canal para backups (opcional)

# Configurações de dificuldade
DIFFICULTY_CONFIG = {
    "fácil": {"points": 20, "emoji": "🟢", "cooldown": 3600},  # 1 hora
    "médio": {"points": 40, "emoji": "🟡", "cooldown": 7200},   # 2 horas
    "difícil": {"points": 80, "emoji": "🔴", "cooldown": 14400}, # 4 horas
    "extremo": {"points": 150, "emoji": "💀", "cooldown": 28800} # 8 horas
}

# Conquistas
ACHIEVEMENTS = [
    {"id": "first_step", "name": "Primeiros Passos", "description": "Alcançou 100 pontos", "points": 100, "icon": "🌱"},
    {"id": "dedicated", "name": "Dedicado", "description": "Streak de 7 dias", "icon": "🔥", "streak": 7},
    {"id": "pro_coder", "name": "Programador Pro", "description": "Alcançou 500 pontos", "points": 500, "icon": "⚡"},
    {"id": "contributor", "name": "Contribuidor", "description": "10 desafios aprovados", "icon": "📚", "submissions": 10},
    {"id": "legend", "name": "Lenda", "description": "Alcançou 1000 pontos", "points": 1000, "icon": "👑"},
    {"id": "reviewer", "name": "Revisor", "description": "Revisou 20 desafios", "icon": "🔍", "reviews": 20},
    {"id": "speedster", "name": "Veloz", "description": "5 desafios em uma semana", "icon": "⚡", "weekly": 5}
]

# Cargos por pontos
ROLE_THRESHOLDS: List[Tuple[int, int]] = [
    (20, 1478360748714496171),
    (240, 1478360114330210304),
    (380, 1478360187571142827),
    (460, 1478360231057559656),
    (540, 1478360274644762748),
    (880, 1478360369889021963),
    (940, 1478360423609925704),
]

# Regex para GitHub
GITHUB_RE = re.compile(r"^https?://(www\.)?github\.com/[\w.-]+/[\w.-]+(/.*)?$", re.IGNORECASE)

# =========================
# CLASSES DE DADOS
# =========================
@dataclass
class Submission:
    id: int
    guild_id: int
    user_id: int
    github_url: str
    description: Optional[str]
    difficulty: str
    status: str  # PENDING | APPROVED | REJECTED
    created_at: str
    reviewed_at: Optional[str]
    reviewed_by: Optional[int]
    points_awarded: int
    points_reverted: bool
    submitted_by: int
    category: Optional[str]

@dataclass
class Achievement:
    user_id: int
    guild_id: int
    achievement_id: str
    unlocked_at: str

@dataclass
class Streak:
    user_id: int
    guild_id: int
    current_streak: int
    longest_streak: int
    last_submission: str

# =========================
# SISTEMA DE ANTI-SPAM
# =========================
class AntiSpam:
    def __init__(self):
        self.user_submissions = defaultdict(lambda: deque(maxlen=10))  # Últimas 10 submissões
        self.cooldowns = defaultdict(dict)  # cooldown por dificuldade
        
    def can_submit(self, user_id: int, difficulty: str) -> Tuple[bool, Optional[str]]:
        """Verifica se usuário pode enviar desafio"""
        # Verificar cooldown por dificuldade
        last_submit = self.cooldowns[user_id].get(difficulty)
        if last_submit:
            cooldown_time = DIFFICULTY_CONFIG[difficulty]["cooldown"]
            time_diff = time.time() - last_submit
            if time_diff < cooldown_time:
                remaining = int(cooldown_time - time_diff)
                return False, f"Aguarde {remaining // 60} minutos para enviar outro desafio {difficulty}."
        
        # Verificar spam (muitas submissões em curto período)
        now = time.time()
        recent = [t for t in self.user_submissions[user_id] if now - t < 3600]  # Última hora
        if len(recent) >= 5:
            return False, "Você está enviando muitos desafios. Aguarde um pouco."
            
        return True, None
    
    def register_submission(self, user_id: int, difficulty: str):
        """Registra uma nova submissão"""
        self.user_submissions[user_id].append(time.time())
        self.cooldowns[user_id][difficulty] = time.time()

anti_spam = AntiSpam()

# =========================
# SISTEMA DE CACHE
# =========================
class PointsCache:
    def __init__(self, ttl: int = 60):
        self.cache = {}
        self.ttl = ttl
        
    def get(self, guild_id: int, user_id: int) -> Optional[int]:
        key = (guild_id, user_id)
        if key in self.cache:
            value, timestamp = self.cache[key]
            if time.time() - timestamp < self.ttl:
                return value
            del self.cache[key]
        return None
        
    def set(self, guild_id: int, user_id: int, points: int):
        key = (guild_id, user_id)
        self.cache[key] = (points, time.time())
        
    def invalidate(self, guild_id: int, user_id: int):
        key = (guild_id, user_id)
        if key in self.cache:
            del self.cache[key]

points_cache = PointsCache()

# =========================
# BANCO DE DADOS MELHORADO
# =========================
class Database:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.init_db()
        
    def get_connection(self):
        return sqlite3.connect(self.db_path)
        
    def init_db(self):
        """Inicializa todas as tabelas do banco"""
        with self.get_connection() as con:
            cur = con.cursor()
            
            # Tabela de pontuação
            cur.execute("""
                CREATE TABLE IF NOT EXISTS scores (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    points INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (guild_id, user_id)
                )
            """)
            
            # Tabela de conquistas
            cur.execute("""
                CREATE TABLE IF NOT EXISTS achievements (
                    user_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    achievement_id TEXT NOT NULL,
                    unlocked_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, guild_id, achievement_id)
                )
            """)
            
            # Tabela de streaks
            cur.execute("""
                CREATE TABLE IF NOT EXISTS streaks (
                    user_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    current_streak INTEGER NOT NULL DEFAULT 0,
                    longest_streak INTEGER NOT NULL DEFAULT 0,
                    last_submission TEXT NOT NULL,
                    PRIMARY KEY (user_id, guild_id)
                )
            """)
            
            # Tabela de submissões (melhorada)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS submissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    github_url TEXT NOT NULL,
                    description TEXT,
                    difficulty TEXT NOT NULL,
                    category TEXT,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT,
                    reviewed_by INTEGER,
                    points_awarded INTEGER NOT NULL,
                    points_reverted BOOLEAN NOT NULL DEFAULT 0,
                    submitted_by INTEGER NOT NULL,
                    log_message_id INTEGER
                )
            """)
            
            # Tabela de revisões
            cur.execute("""
                CREATE TABLE IF NOT EXISTS reviews (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    submission_id INTEGER NOT NULL,
                    reviewer_id INTEGER NOT NULL,
                    reviewed_at TEXT NOT NULL,
                    FOREIGN KEY (submission_id) REFERENCES submissions(id)
                )
            """)
            
            # Tabela de configuração do servidor
            cur.execute("""
                CREATE TABLE IF NOT EXISTS guild_config (
                    guild_id INTEGER PRIMARY KEY,
                    log_channel_id INTEGER,
                    backup_channel_id INTEGER,
                    welcome_channel_id INTEGER,
                    review_role_id INTEGER,
                    min_review_rank INTEGER DEFAULT 100,
                    double_points_event BOOLEAN DEFAULT 0,
                    event_end_time TEXT
                )
            """)
            
            # Índices para performance
            cur.execute("CREATE INDEX IF NOT EXISTS idx_scores_points ON scores(points DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_status ON submissions(status)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_user ON submissions(user_id)")
            
            con.commit()
            
    # ===== Métodos de Pontuação =====
    def add_points(self, guild_id: int, user_id: int, amount: int) -> int:
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                INSERT INTO scores (guild_id, user_id, points, updated_at)
                VALUES (?, ?, ?, datetime('now'))
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                    points = points + excluded.points,
                    updated_at = datetime('now')
            """, (guild_id, user_id, amount))
            
            cur.execute(
                "SELECT points FROM scores WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id)
            )
            total = int(cur.fetchone()[0])
            con.commit()
            
            # Invalidar cache
            points_cache.invalidate(guild_id, user_id)
            return total
            
    def get_points(self, guild_id: int, user_id: int) -> int:
        # Verificar cache primeiro
        cached = points_cache.get(guild_id, user_id)
        if cached is not None:
            return cached
            
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute(
                "SELECT points FROM scores WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id)
            )
            row = cur.fetchone()
            points = int(row[0]) if row else 0
            
            # Atualizar cache
            points_cache.set(guild_id, user_id, points)
            return points
            
    # ===== Métodos de Submissão =====
    def create_submission(self, guild_id: int, user_id: int, github_url: str, 
                         description: Optional[str], difficulty: str, points_awarded: int,
                         submitted_by: int, category: Optional[str] = None) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                INSERT INTO submissions
                    (guild_id, user_id, github_url, description, difficulty, category,
                     status, created_at, points_awarded, submitted_by)
                VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
            """, (guild_id, user_id, github_url, description, difficulty, category,
                  now, points_awarded, submitted_by))
            submission_id = int(cur.lastrowid)
            con.commit()
            
            logger.info(f"Nova submissão criada: ID {submission_id} por {submitted_by} para {user_id}")
            return submission_id
            
    def get_submission(self, submission_id: int) -> Optional[Submission]:
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                SELECT id, guild_id, user_id, github_url, description, difficulty,
                       category, status, created_at, reviewed_at, reviewed_by,
                       points_awarded, points_reverted, submitted_by, log_message_id
                FROM submissions WHERE id = ?
            """, (submission_id,))
            row = cur.fetchone()
            if not row:
                return None
                
            return Submission(
                id=int(row[0]),
                guild_id=int(row[1]),
                user_id=int(row[2]),
                github_url=str(row[3]),
                description=row[4],
                difficulty=str(row[5]),
                category=row[6],
                status=str(row[7]),
                created_at=str(row[8]),
                reviewed_at=row[9],
                reviewed_by=int(row[10]) if row[10] else None,
                points_awarded=int(row[11]),
                points_reverted=bool(row[12]),
                submitted_by=int(row[13]),
                log_message_id=int(row[14]) if row[14] else None
            )
            
    def update_submission_status(self, submission_id: int, status: str, reviewed_by: int):
        now = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                UPDATE submissions 
                SET status = ?, reviewed_at = ?, reviewed_by = ?
                WHERE id = ?
            """, (status, now, reviewed_by, submission_id))
            con.commit()
            
            # Registrar revisão
            cur.execute("""
                INSERT INTO reviews (submission_id, reviewer_id, reviewed_at)
                VALUES (?, ?, ?)
            """, (submission_id, reviewed_by, now))
            con.commit()
            
    def get_pending_submissions(self, guild_id: int, limit: int = 10) -> List[Submission]:
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                SELECT id, guild_id, user_id, github_url, description, difficulty,
                       category, status, created_at, reviewed_at, reviewed_by,
                       points_awarded, points_reverted, submitted_by, log_message_id
                FROM submissions 
                WHERE guild_id = ? AND status = 'PENDING'
                ORDER BY created_at ASC
                LIMIT ?
            """, (guild_id, limit))
            
            return [Submission(
                id=int(row[0]), guild_id=int(row[1]), user_id=int(row[2]),
                github_url=str(row[3]), description=row[4], difficulty=str(row[5]),
                category=row[6], status=str(row[7]), created_at=str(row[8]),
                reviewed_at=row[9], reviewed_by=int(row[10]) if row[10] else None,
                points_awarded=int(row[11]), points_reverted=bool(row[12]),
                submitted_by=int(row[13]), log_message_id=int(row[14]) if row[14] else None
            ) for row in cur.fetchall()]
            
    def get_user_submissions(self, guild_id: int, user_id: int, limit: int = 10) -> List[Submission]:
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                SELECT id, guild_id, user_id, github_url, description, difficulty,
                       category, status, created_at, reviewed_at, reviewed_by,
                       points_awarded, points_reverted, submitted_by, log_message_id
                FROM submissions 
                WHERE guild_id = ? AND user_id = ?
                ORDER BY created_at DESC
                LIMIT ?
            """, (guild_id, user_id, limit))
            
            return [Submission(
                id=int(row[0]), guild_id=int(row[1]), user_id=int(row[2]),
                github_url=str(row[3]), description=row[4], difficulty=str(row[5]),
                category=row[6], status=str(row[7]), created_at=str(row[8]),
                reviewed_at=row[9], reviewed_by=int(row[10]) if row[10] else None,
                points_awarded=int(row[11]), points_reverted=bool(row[12]),
                submitted_by=int(row[13]), log_message_id=int(row[14]) if row[14] else None
            ) for row in cur.fetchall()]
            
    # ===== Métodos de Conquistas =====
    def check_achievements(self, guild_id: int, user_id: int) -> List[str]:
        """Verifica e desbloqueia conquistas elegíveis"""
        with self.get_connection() as con:
            cur = con.cursor()
            
            # Pegar informações do usuário
            points = self.get_points(guild_id, user_id)
            
            # Contar submissões aprovadas
            cur.execute("""
                SELECT COUNT(*) FROM submissions 
                WHERE guild_id = ? AND user_id = ? AND status = 'APPROVED'
            """, (guild_id, user_id))
            approved_count = cur.fetchone()[0]
            
            # Contar revisões feitas
            cur.execute("""
                SELECT COUNT(*) FROM reviews r
                JOIN submissions s ON r.submission_id = s.id
                WHERE s.guild_id = ? AND r.reviewer_id = ?
            """, (guild_id, user_id))
            review_count = cur.fetchone()[0]
            
            # Pegar streak
            streak = self.get_streak(guild_id, user_id)
            
            # Verificar cada conquista
            new_achievements = []
            for ach in ACHIEVEMENTS:
                # Verificar se já tem
                cur.execute("""
                    SELECT 1 FROM achievements 
                    WHERE guild_id = ? AND user_id = ? AND achievement_id = ?
                """, (guild_id, user_id, ach["id"]))
                if cur.fetchone():
                    continue
                    
                # Verificar condições
                unlocked = False
                if "points" in ach and points >= ach["points"]:
                    unlocked = True
                elif "submissions" in ach and approved_count >= ach["submissions"]:
                    unlocked = True
                elif "reviews" in ach and review_count >= ach["reviews"]:
                    unlocked = True
                elif "streak" in ach and streak.current_streak >= ach["streak"]:
                    unlocked = True
                elif "weekly" in ach:
                    # Verificar submissões na última semana
                    week_ago = (datetime.now() - timedelta(days=7)).isoformat()
                    cur.execute("""
                        SELECT COUNT(*) FROM submissions 
                        WHERE guild_id = ? AND user_id = ? AND created_at > ?
                    """, (guild_id, user_id, week_ago))
                    if cur.fetchone()[0] >= ach["weekly"]:
                        unlocked = True
                        
                if unlocked:
                    now = datetime.now(timezone.utc).isoformat()
                    cur.execute("""
                        INSERT INTO achievements (user_id, guild_id, achievement_id, unlocked_at)
                        VALUES (?, ?, ?, ?)
                    """, (user_id, guild_id, ach["id"], now))
                    new_achievements.append(ach["name"])
                    
            con.commit()
            return new_achievements
            
    def get_user_achievements(self, guild_id: int, user_id: int) -> List[Dict]:
        """Retorna lista de conquistas do usuário"""
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                SELECT achievement_id, unlocked_at FROM achievements
                WHERE guild_id = ? AND user_id = ?
                ORDER BY unlocked_at DESC
            """, (guild_id, user_id))
            
            achievements = []
            for ach_id, unlocked_at in cur.fetchall():
                ach_info = next((a for a in ACHIEVEMENTS if a["id"] == ach_id), None)
                if ach_info:
                    achievements.append({
                        **ach_info,
                        "unlocked_at": unlocked_at
                    })
            return achievements
            
    # ===== Métodos de Streak =====
    def update_streak(self, guild_id: int, user_id: int) -> Streak:
        """Atualiza streak do usuário"""
        with self.get_connection() as con:
            cur = con.cursor()
            now = datetime.now(timezone.utc).date()
            
            # Verificar streak atual
            cur.execute("""
                SELECT current_streak, longest_streak, last_submission
                FROM streaks WHERE guild_id = ? AND user_id = ?
            """, (guild_id, user_id))
            row = cur.fetchone()
            
            if row:
                current_streak, longest_streak, last_submission = row
                last_date = datetime.fromisoformat(last_submission).date()
                
                # Calcular diferença de dias
                days_diff = (now - last_date).days
                
                if days_diff == 1:  # Submeteu ontem
                    current_streak += 1
                elif days_diff > 1:  # Pulou dias
                    current_streak = 1
                else:  # Mesmo dia, streak mantém
                    current_streak = max(current_streak, 1)
                    
                longest_streak = max(longest_streak, current_streak)
            else:
                current_streak = 1
                longest_streak = 1
                
            # Atualizar streak
            cur.execute("""
                INSERT INTO streaks (guild_id, user_id, current_streak, longest_streak, last_submission)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                    current_streak = excluded.current_streak,
                    longest_streak = excluded.longest_streak,
                    last_submission = excluded.last_submission
            """, (guild_id, user_id, current_streak, longest_streak, now.isoformat()))
            
            con.commit()
            
            return Streak(
                user_id=user_id,
                guild_id=guild_id,
                current_streak=current_streak,
                longest_streak=longest_streak,
                last_submission=now.isoformat()
            )
            
    def get_streak(self, guild_id: int, user_id: int) -> Streak:
        """Retorna streak do usuário"""
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                SELECT current_streak, longest_streak, last_submission
                FROM streaks WHERE guild_id = ? AND user_id = ?
            """, (guild_id, user_id))
            row = cur.fetchone()
            
            if row:
                return Streak(
                    user_id=user_id,
                    guild_id=guild_id,
                    current_streak=int(row[0]),
                    longest_streak=int(row[1]),
                    last_submission=str(row[2])
                )
            else:
                return Streak(
                    user_id=user_id,
                    guild_id=guild_id,
                    current_streak=0,
                    longest_streak=0,
                    last_submission=""
                )
                
    # ===== Métodos de Estatísticas =====
    def get_server_stats(self, guild_id: int) -> Dict:
        """Retorna estatísticas do servidor"""
        with self.get_connection() as con:
            cur = con.cursor()
            stats = {}
            
            # Total de usuários com pontos
            cur.execute("SELECT COUNT(*) FROM scores WHERE guild_id = ?", (guild_id,))
            stats["total_users"] = cur.fetchone()[0]
            
            # Total de submissões
            cur.execute("SELECT COUNT(*) FROM submissions WHERE guild_id = ?", (guild_id,))
            stats["total_submissions"] = cur.fetchone()[0]
            
            # Submissões por status
            for status in ['PENDING', 'APPROVED', 'REJECTED']:
                cur.execute("""
                    SELECT COUNT(*) FROM submissions 
                    WHERE guild_id = ? AND status = ?
                """, (guild_id, status))
                stats[f"{status.lower()}_count"] = cur.fetchone()[0]
                
            # Média de pontos
            cur.execute("""
                SELECT AVG(points) FROM scores WHERE guild_id = ?
            """, (guild_id,))
            stats["avg_points"] = round(cur.fetchone()[0] or 0, 2)
            
            # Top 3 usuários
            cur.execute("""
                SELECT user_id, points FROM scores 
                WHERE guild_id = ? 
                ORDER BY points DESC 
                LIMIT 3
            """, (guild_id,))
            stats["top_users"] = [(int(uid), int(pts)) for uid, pts in cur.fetchall()]
            
            # Submissões por dificuldade
            for diff in DIFFICULTY_CONFIG:
                cur.execute("""
                    SELECT COUNT(*) FROM submissions 
                    WHERE guild_id = ? AND difficulty = ?
                """, (guild_id, diff))
                stats[f"{diff}_submissions"] = cur.fetchone()[0]
                
            return stats
            
    # ===== Métodos de Configuração =====
    def set_log_channel(self, guild_id: int, channel_id: int):
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                INSERT INTO guild_config (guild_id, log_channel_id)
                VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    log_channel_id = excluded.log_channel_id
            """, (guild_id, channel_id))
            con.commit()
            logger.info(f"Log channel configurado para guild {guild_id}: {channel_id}")
            
    def get_log_channel(self, guild_id: int) -> Optional[int]:
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT log_channel_id FROM guild_config WHERE guild_id = ?", (guild_id,))
            row = cur.fetchone()
            return int(row[0]) if row and row[0] else None
            
    def start_double_points_event(self, guild_id: int, duration_hours: int):
        end_time = (datetime.now() + timedelta(hours=duration_hours)).isoformat()
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                INSERT INTO guild_config (guild_id, double_points_event, event_end_time)
                VALUES (?, 1, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    double_points_event = 1,
                    event_end_time = excluded.event_end_time
            """, (guild_id, end_time))
            con.commit()
            
    def is_double_points_active(self, guild_id: int) -> bool:
        with self.get_connection() as con:
            cur = con.cursor()
            cur.execute("""
                SELECT double_points_event, event_end_time 
                FROM guild_config WHERE guild_id = ?
            """, (guild_id,))
            row = cur.fetchone()
            if not row or not row[0]:
                return False
                
            end_time = datetime.fromisoformat(row[1])
            return datetime.now() < end_time

# =========================
# INICIALIZAR BANCO DE DADOS
# =========================
db = Database(DB_PATH)

# =========================
# VIEWS INTERATIVAS
# =========================
class DifficultySelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(
                label=difficulty.capitalize(),
                description=f"{config['points']} pontos - Cooldown: {config['cooldown']//3600}h",
                emoji=config['emoji'],
                value=difficulty
            )
            for difficulty, config in DIFFICULTY_CONFIG.items()
        ]
        super().__init__(placeholder="Escolha a dificuldade...", options=options)
        
    async def callback(self, interaction: discord.Interaction):
        self.view.difficulty = self.values[0]
        self.view.difficulty_emoji = DIFFICULTY_CONFIG[self.values[0]]['emoji']
        self.view.points = DIFFICULTY_CONFIG[self.values[0]]['points']
        
        # Habilitar próximo passo
        self.view.link_input.disabled = False
        await interaction.response.edit_message(
            content=f"✅ Dificuldade selecionada: {self.view.difficulty_emoji} **{self.values[0].capitalize()}** ({self.view.points} pontos)",
            view=self.view
        )

class CategorySelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label="Algoritmos", emoji="🧮", value="algorithms"),
            discord.SelectOption(label="Estrutura de Dados", emoji="📊", value="data_structures"),
            discord.SelectOption(label="Web", emoji="🌐", value="web"),
            discord.SelectOption(label="Mobile", emoji="📱", value="mobile"),
            discord.SelectOption(label="Jogos", emoji="🎮", value="games"),
            discord.SelectOption(label="Outro", emoji="📌", value="other")
        ]
        super().__init__(placeholder="Escolha a categoria (opcional)...", options=options, required=False)
        
    async def callback(self, interaction: discord.Interaction):
        self.view.category = self.values[0] if self.values else None
        await interaction.response.edit_message(view=self.view)

class SubmissionModal(Modal, title="Enviar Desafio"):
    def __init__(self, difficulty: str, points: int, category: Optional[str] = None):
        super().__init__()
        self.difficulty = difficulty
        self.points = points
        self.category = category
        
        self.link = TextInput(
            label="Link do GitHub",
            placeholder="https://github.com/usuario/repositorio",
            required=True,
            min_length=10,
            max_length=200
        )
        self.add_item(self.link)
        
        self.description = TextInput(
            label="Descrição (opcional)",
            placeholder="Explique brevemente o que você fez...",
            required=False,
            style=discord.TextStyle.paragraph,
            max_length=500
        )
        self.add_item(self.description)
        
    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        
        # Validar URL
        if not GITHUB_RE.match(self.link.value.strip()):
            await interaction.followup.send(
                "❌ Link inválido. Envie um link do GitHub válido.",
                ephemeral=True
            )
            return
            
        # Verificar anti-spam
        can_submit, reason = anti_spam.can_submit(interaction.user.id, self.difficulty)
        if not can_submit:
            await interaction.followup.send(f"❌ {reason}", ephemeral=True)
            return
            
        # Verificar evento de pontos dobrados
        points_multiplier = 2 if db.is_double_points_active(interaction.guild.id) else 1
        final_points = self.points * points_multiplier
        
        # Criar submissão
        submission_id = db.create_submission(
            interaction.guild.id,
            interaction.user.id,
            self.link.value.strip(),
            self.description.value if self.description.value else None,
            self.difficulty,
            final_points,
            interaction.user.id,
            self.category
        )
        
        # Registrar no anti-spam
        anti_spam.register_submission(interaction.user.id, self.difficulty)
        
        # Atualizar streak
        streak = db.update_streak(interaction.guild.id, interaction.user.id)
        
        # Adicionar pontos (já que é aprovado automaticamente?)
        new_total = db.add_points(interaction.guild.id, interaction.user.id, final_points)
        
        # Verificar conquistas
        new_achievements = db.check_achievements(interaction.guild.id, interaction.user.id)
        
        # Enviar para canal de log
        await self.send_to_log_channel(interaction, submission_id, final_points, streak)
        
        # Resposta para o usuário
        response = f"✅ Desafio enviado! Você ganhou **+{final_points}** pontos! (Total: **{new_total}**)\n"
        response += f"📊 Streak atual: **{streak.current_streak}** dias 🔥\n"
        response += f"🆔 ID do envio: `{submission_id}`"
        
        if new_achievements:
            response += f"\n\n🏆 **Novas conquistas!**\n" + "\n".join(f"• {ach}" for ach in new_achievements)
            
        if points_multiplier > 1:
            response += "\n\n✨ **EVENTO ESPECIAL!** Pontos dobrados! ✨"
            
        await interaction.followup.send(response, ephemeral=True)
        
    async def send_to_log_channel(self, interaction: discord.Interaction, submission_id: int, points: int, streak: Streak):
        log_channel_id = db.get_log_channel(interaction.guild.id)
        if not log_channel_id:
            return
            
        log_channel = interaction.guild.get_channel(log_channel_id)
        if not isinstance(log_channel, discord.TextChannel):
            return
            
        embed = discord.Embed(
            title=f"{DIFFICULTY_CONFIG[self.difficulty]['emoji']} Novo Desafio - {self.difficulty.capitalize()}",
            description=f"**ID:** `{submission_id}`\n**Usuário:** {interaction.user.mention}\n**Pontos:** {points}",
            color=discord.Color.blue(),
            timestamp=datetime.now()
        )
        
        embed.add_field(name="🔗 Link", value=f"[Clique aqui]({self.link.value})", inline=False)
        
        if self.description.value:
            embed.add_field(name="📝 Descrição", value=self.description.value[:500], inline=False)
            
        if self.category:
            embed.add_field(name="📌 Categoria", value=self.category.capitalize(), inline=True)
            
        embed.add_field(name="🔥 Streak", value=f"{streak.current_streak} dias", inline=True)
        
        # Botões de ação
        view = SubmissionActionsView(submission_id)
        
        await log_channel.send(embed=embed, view=view)

class SubmissionActionsView(View):
    def __init__(self, submission_id: int):
        super().__init__(timeout=None)
        self.submission_id = submission_id
        
    @discord.ui.button(label="✅ Aprovar", style=discord.ButtonStyle.success, custom_id=f"approve_{submission_id}")
    async def approve_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_staff(interaction):
            await interaction.response.send_message("❌ Só staff pode fazer isso!", ephemeral=True)
            return
            
        sub = db.get_submission(self.submission_id)
        if not sub:
            await interaction.response.send_message("❌ Submissão não encontrada!", ephemeral=True)
            return
            
        if sub.status != "PENDING":
            await interaction.response.send_message(f"❌ Esta submissão já foi {sub.status.lower()}!", ephemeral=True)
            return
            
        # Modal para bonus
        modal = ApproveModal(self.submission_id)
        await interaction.response.send_modal(modal)
        
    @discord.ui.button(label="❌ Rejeitar", style=discord.ButtonStyle.danger, custom_id=f"reject_{submission_id}")
    async def reject_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_staff(interaction):
            await interaction.response.send_message("❌ Só staff pode fazer isso!", ephemeral=True)
            return
            
        modal = RejectModal(self.submission_id)
        await interaction.response.send_modal(modal)
        
    @discord.ui.button(label="🔍 Ver Detalhes", style=discord.ButtonStyle.secondary, custom_id=f"details_{submission_id}")
    async def details_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        sub = db.get_submission(self.submission_id)
        if not sub:
            await interaction.response.send_message("❌ Submissão não encontrada!", ephemeral=True)
            return
            
        user = await get_member_safe(interaction.guild, sub.user_id)
        submitted_by = await get_member_safe(interaction.guild, sub.submitted_by)
        
        embed = discord.Embed(
            title=f"Detalhes da Submissão #{sub.id}",
            color=discord.Color.blue()
        )
        
        embed.add_field(name="Status", value=f"**{sub.status}**", inline=True)
        embed.add_field(name="Dificuldade", value=f"{DIFFICULTY_CONFIG[sub.difficulty]['emoji']} {sub.difficulty.capitalize()}", inline=True)
        embed.add_field(name="Categoria", value=sub.category.capitalize() if sub.category else "Não definida", inline=True)
        embed.add_field(name="Usuário", value=user.mention if user else f"ID: {sub.user_id}", inline=True)
        embed.add_field(name="Pontos", value=sub.points_awarded, inline=True)
        embed.add_field(name="Enviado por", value=submitted_by.mention if submitted_by else f"ID: {sub.submitted_by}", inline=True)
        embed.add_field(name="Data", value=f"<t:{int(datetime.fromisoformat(sub.created_at).timestamp())}:F>", inline=False)
        
        if sub.reviewed_at:
            reviewed_by = await get_member_safe(interaction.guild, sub.reviewed_by)
            embed.add_field(name="Revisado por", value=reviewed_by.mention if reviewed_by else f"ID: {sub.reviewed_by}", inline=True)
            embed.add_field(name="Data da revisão", value=f"<t:{int(datetime.fromisoformat(sub.reviewed_at).timestamp())}:F>", inline=True)
            
        embed.add_field(name="🔗 Link", value=f"[GitHub]({sub.github_url})", inline=False)
        
        if sub.description:
            embed.add_field(name="Descrição", value=sub.description, inline=False)
            
        await interaction.response.send_message(embed=embed, ephemeral=True)

class ApproveModal(Modal, title="Aprovar Desafio"):
    def __init__(self, submission_id: int):
        super().__init__()
        self.submission_id = submission_id
        
        self.bonus = TextInput(
            label="Pontos bônus (opcional)",
            placeholder="0",
            required=False,
            max_length=4
        )
        self.add_item(self.bonus)
        
        self.feedback = TextInput(
            label="Feedback (opcional)",
            placeholder="Parabéns pelo trabalho!",
            required=False,
            style=discord.TextStyle.paragraph,
            max_length=500
        )
        self.add_item(self.feedback)
        
    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        
        sub = db.get_submission(self.submission_id)
        if not sub:
            await interaction.followup.send("❌ Submissão não encontrada!", ephemeral=True)
            return
            
        # Atualizar status
        db.update_submission_status(self.submission_id, "APPROVED", interaction.user.id)
        
        # Adicionar pontos bônus
        bonus_points = int(self.bonus.value) if self.bonus.value and self.bonus.value.isdigit() else 0
        if bonus_points > 0:
            new_total = db.add_points(sub.guild_id, sub.user_id, bonus_points)
        else:
            new_total = db.get_points(sub.guild_id, sub.user_id)
            
        # Registrar revisão para conquistas
        db.check_achievements(sub.guild_id, interaction.user.id)
        
        # Verificar conquistas do usuário
        new_achievements = db.check_achievements(sub.guild_id, sub.user_id)
        
        # Atualizar embed original
        try:
            log_channel_id = db.get_log_channel(sub.guild_id)
            if log_channel_id and sub.log_message_id:
                log_channel = interaction.guild.get_channel(log_channel_id)
                if log_channel:
                    msg = await log_channel.fetch_message(sub.log_message_id)
                    if msg:
                        embed = msg.embeds[0]
                        embed.title = f"✅ {embed.title.replace('Novo Desafio', 'Desafio Aprovado')}"
                        embed.color = discord.Color.green()
                        embed.add_field(name="Aprovado por", value=interaction.user.mention, inline=True)
                        if bonus_points > 0:
                            embed.add_field(name="Bônus", value=f"+{bonus_points} pontos", inline=True)
                        await msg.edit(embed=embed, view=None)
        except Exception as e:
            logger.error(f"Erro ao atualizar embed: {e}")
            
        # Notificar usuário
        user = await get_member_safe(interaction.guild, sub.user_id)
        if user:
            try:
                dm_msg = f"✅ Seu desafio #{sub.id} foi **aprovado**!"
                if bonus_points > 0:
                    dm_msg += f"\n✨ Bônus: +{bonus_points} pontos!"
                if self.feedback.value:
                    dm_msg += f"\n📝 Feedback: {self.feedback.value}"
                if new_achievements:
                    dm_msg += f"\n\n🏆 **Novas conquistas!**\n" + "\n".join(f"• {ach}" for ach in new_achievements)
                await user.send(dm_msg)
            except:
                pass
                
        # Resposta
        response = f"✅ Desafio #{self.submission_id} aprovado!"
        if bonus_points > 0:
            response += f" Bônus: +{bonus_points} pontos (total: {new_total})"
        await interaction.followup.send(response, ephemeral=True)
        
        logger.info(f"Submissão {self.submission_id} aprovada por {interaction.user.id}")

class RejectModal(Modal, title="Rejeitar Desafio"):
    def __init__(self, submission_id: int):
        super().__init__()
        self.submission_id = submission_id
        
        self.reason = TextInput(
            label="Motivo da rejeição",
            placeholder="Explique o motivo...",
            required=True,
            style=discord.TextStyle.paragraph,
            max_length=500
        )
        self.add_item(self.reason)
        
    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        
        sub = db.get_submission(self.submission_id)
        if not sub:
            await interaction.followup.send("❌ Submissão não encontrada!", ephemeral=True)
            return
            
        # Atualizar status
        db.update_submission_status(self.submission_id, "REJECTED", interaction.user.id)
        
        # Remover pontos se necessário (implementar lógica de reverter)
        if sub.points_awarded > 0:
            new_total = db.add_points(sub.guild_id, sub.user_id, -sub.points_awarded)
            
        # Atualizar embed original
        try:
            log_channel_id = db.get_log_channel(sub.guild_id)
            if log_channel_id and sub.log_message_id:
                log_channel = interaction.guild.get_channel(log_channel_id)
                if log_channel:
                    msg = await log_channel.fetch_message(sub.log_message_id)
                    if msg:
                        embed = msg.embeds[0]
                        embed.title = f"❌ {embed.title.replace('Novo Desafio', 'Desafio Rejeitado')}"
                        embed.color = discord.Color.red()
                        embed.add_field(name="Rejeitado por", value=interaction.user.mention, inline=True)
                        embed.add_field(name="Motivo", value=self.reason.value[:500], inline=False)
                        await msg.edit(embed=embed, view=None)
        except Exception as e:
            logger.error(f"Erro ao atualizar embed: {e}")
            
        # Notificar usuário
        user = await get_member_safe(interaction.guild, sub.user_id)
        if user:
            try:
                await user.send(
                    f"❌ Seu desafio #{sub.id} foi **rejeitado**.\n"
                    f"📝 Motivo: {self.reason.value}"
                )
            except:
                pass
                
        await interaction.followup.send(f"❌ Desafio #{self.submission_id} rejeitado.", ephemeral=True)
        
        logger.info(f"Submissão {self.submission_id} rejeitada por {interaction.user.id}")

# =========================
# UTILITÁRIOS
# =========================
def is_staff(interaction: discord.Interaction) -> bool:
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    perms = interaction.user.guild_permissions
    return perms.administrator or perms.manage_guild

async def get_member_safe(guild: discord.Guild, user_id: int) -> Optional[discord.Member]:
    member = guild.get_member(user_id)
    if member:
        return member
    try:
        return await guild.fetch_member(user_id)
    except discord.NotFound:
        return None
    except discord.Forbidden:
        return None

async def backup_database():
    """Faz backup do banco de dados"""
    while True:
        await asyncio.sleep(86400)  # A cada 24 horas
        try:
            backup_path = f"backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
            
            # Copiar arquivo
            import shutil
            shutil.copy2(DB_PATH, backup_path)
            
            # Se tiver canal de backup configurado, enviar
            if BACKUP_CHANNEL_ID:
                # Lógica para enviar para o Discord
                pass
                
            # Manter apenas últimos 7 backups
            backups = sorted([f for f in os.listdir() if f.startswith("backup_")])
            for old_backup in backups[:-7]:
                os.remove(old_backup)
                
            logger.info(f"Backup realizado: {backup_path}")
        except Exception as e:
            logger.error(f"Erro no backup: {e}")

# =========================
# CLIENT DO BOT
# =========================
class MyClient(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        
    async def setup_hook(self):
        if DEV_GUILD_ID and DEV_GUILD_ID != 0:
            guild = discord.Object(id=DEV_GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
            
        # Iniciar task de backup
        self.loop.create_task(backup_database())
        
        logger.info("Bot configurado e pronto!")

client = MyClient()

# =========================
# EVENTOS
# =========================
@client.event
async def on_ready():
    logger.info(f"Bot logado como {client.user} (ID: {client.user.id})")
    await client.change_presence(
        activity=discord.Activity(
            type=discord.ActivityType.watching,
            name="desafios | /enviar_desafio"
        )
    )

# =========================
# COMANDOS SLASH
# =========================

# -------- Configuração --------
@client.tree.command(name="config", description="Configurações do bot (staff)")
@app_commands.default_permissions(administrator=True)
async def config(interaction: discord.Interaction):
    """Menu de configurações"""
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
        
    embed = discord.Embed(
        title="⚙️ Configurações do Bot",
        description="Use os botões abaixo para configurar:",
        color=discord.Color.blue()
    )
    
    view = ConfigView()
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

class ConfigView(View):
    def __init__(self):
        super().__init__(timeout=60)
        
    @discord.ui.button(label="📝 Canal de Log", style=discord.ButtonStyle.primary)
    async def log_channel(self, interaction: discord.Interaction, button: discord.ui.Button):
        modal = LogChannelModal()
        await interaction.response.send_modal(modal)
        
    @discord.ui.button(label="✨ Evento Pontos Dobrados", style=discord.ButtonStyle.success)
    async def double_points(self, interaction: discord.Interaction, button: discord.ui.Button):
        modal = DoublePointsModal()
        await interaction.response.send_modal(modal)
        
    @discord.ui.button(label="📊 Estatísticas", style=discord.ButtonStyle.secondary)
    async def stats(self, interaction: discord.Interaction, button: discord.ui.Button):
        stats = db.get_server_stats(interaction.guild.id)
        
        embed = discord.Embed(
            title="📊 Estatísticas do Servidor",
            color=discord.Color.gold()
        )
        
        embed.add_field(name="👥 Usuários", value=stats["total_users"], inline=True)
        embed.add_field(name="📝 Total de Desafios", value=stats["total_submissions"], inline=True)
        embed.add_field(name="⏳ Pendentes", value=stats["pending_count"], inline=True)
        embed.add_field(name="✅ Aprovados", value=stats["approved_count"], inline=True)
        embed.add_field(name="❌ Rejeitados", value=stats["rejected_count"], inline=True)
        embed.add_field(name="📊 Média de Pontos", value=stats["avg_points"], inline=True)
        
        # Submissões por dificuldade
        diff_text = ""
        for diff in DIFFICULTY_CONFIG:
            count = stats.get(f"{diff}_submissions", 0)
            diff_text += f"{DIFFICULTY_CONFIG[diff]['emoji']} {diff.capitalize()}: {count}\n"
        embed.add_field(name="🎯 Por Dificuldade", value=diff_text, inline=False)
        
        # Top 3
        if stats["top_users"]:
            top_text = ""
            for i, (uid, pts) in enumerate(stats["top_users"][:3], 1):
                user = await get_member_safe(interaction.guild, uid)
                name = user.display_name if user else f"Usuário {uid}"
                top_text += f"**#{i}** {name}: {pts} pts\n"
            embed.add_field(name="🏆 Top 3", value=top_text, inline=False)
            
        await interaction.response.send_message(embed=embed, ephemeral=True)

class LogChannelModal(Modal, title="Configurar Canal de Log"):
    def __init__(self):
        super().__init__()
        self.channel_id = TextInput(
            label="ID do Canal",
            placeholder="Digite o ID do canal...",
            required=True
        )
        self.add_item(self.channel_id)
        
    async def on_submit(self, interaction: discord.Interaction):
        try:
            channel_id = int(self.channel_id.value)
            channel = interaction.guild.get_channel(channel_id)
            if not channel:
                await interaction.response.send_message("❌ Canal não encontrado!", ephemeral=True)
                return
                
            db.set_log_channel(interaction.guild.id, channel_id)
            await interaction.response.send_message(
                f"✅ Canal de log configurado para {channel.mention}",
                ephemeral=True
            )
            logger.info(f"Log channel configurado por {interaction.user.id}")
        except ValueError:
            await interaction.response.send_message("❌ ID inválido!", ephemeral=True)

class DoublePointsModal(Modal, title="Evento de Pontos Dobrados"):
    def __init__(self):
        super().__init__()
        self.hours = TextInput(
            label="Duração (horas)",
            placeholder="24",
            required=True,
            max_length=3
        )
        self.add_item(self.hours)
        
    async def on_submit(self, interaction: discord.Interaction):
        try:
            hours = int(self.hours.value)
            if hours < 1 or hours > 168:  # Máximo 1 semana
                await interaction.response.send_message("❌ Duração deve ser entre 1 e 168 horas!", ephemeral=True)
                return
                
            db.start_double_points_event(interaction.guild.id, hours)
            
            end_time = datetime.now() + timedelta(hours=hours)
            timestamp = int(end_time.timestamp())
            
            # Anunciar no canal de log
            log_channel_id = db.get_log_channel(interaction.guild.id)
            if log_channel_id:
                log_channel = interaction.guild.get_channel(log_channel_id)
                if log_channel:
                    embed = discord.Embed(
                        title="✨ EVENTO ESPECIAL ✨",
                        description=f"**Pontos Dobrados Ativados!**\n\n"
                                   f"Todos os desafios valerão **o dobro de pontos**!\n"
                                   f"⏰ Termina em: <t:{timestamp}:R>",
                        color=discord.Color.gold()
                    )
                    await log_channel.send(embed=embed)
                    
            await interaction.response.send_message(
                f"✅ Evento de pontos dobrados iniciado! Duração: {hours} horas",
                ephemeral=True
            )
        except ValueError:
            await interaction.response.send_message("❌ Valor inválido!", ephemeral=True)

# -------- Enviar Desafio --------
@client.tree.command(
    name="enviar_desafio",
    description="Envia um desafio (GitHub) para revisão"
)
async def enviar_desafio(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
        
    # Verificar se canal de log está configurado
    if not db.get_log_channel(interaction.guild.id):
        await interaction.response.send_message(
            "❌ Canal de log não configurado. Peça pra staff usar `/config`.",
            ephemeral=True
        )
        return
        
    # View com selects
    view = SubmissionView()
    await interaction.response.send_message(
        "📝 **Enviar Novo Desafio**\n\n"
        "Por favor, selecione a dificuldade primeiro:",
        view=view,
        ephemeral=True
    )

class SubmissionView(View):
    def __init__(self):
        super().__init__(timeout=300)  # 5 minutos
        self.difficulty = None
        self.difficulty_emoji = None
        self.points = None
        self.category = None
        
        # Adicionar selects
        self.add_item(DifficultySelect())
        self.add_item(CategorySelect())
        
        # Link input (desabilitado inicialmente)
        self.link_input = discord.ui.Button(
            label="Continuar para o link",
            style=discord.ButtonStyle.success,
            disabled=True,
            custom_id="continue_to_link"
        )
        self.link_input.callback = self.continue_to_link
        self.add_item(self.link_input)
        
    async def continue_to_link(self, interaction: discord.Interaction):
        if not self.difficulty:
            await interaction.response.send_message("❌ Selecione uma dificuldade primeiro!", ephemeral=True)
            return
            
        # Abrir modal para link e descrição
        modal = SubmissionModal(self.difficulty, self.points, self.category)
        await interaction.response.send_modal(modal)

# -------- Gerenciar Desafios --------
@client.tree.command(name="desafios_pendentes", description="Lista desafios aguardando revisão (staff)")
async def desafios_pendentes(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
    if not is_staff(interaction):
        await interaction.response.send_message("Sem permissão.", ephemeral=True)
        return
        
    pending = db.get_pending_submissions(interaction.guild.id, limit=25)
    
    if not pending:
        await interaction.response.send_message("✅ Nenhum desafio pendente!", ephemeral=True)
        return
        
    embed = discord.Embed(
        title="⏳ Desafios Pendentes",
        description=f"Total: {len(pending)}",
        color=discord.Color.orange()
    )
    
    for sub in pending[:10]:  # Mostrar apenas 10
        user = await get_member_safe(interaction.guild, sub.user_id)
        user_name = user.display_name if user else f"ID: {sub.user_id}"
        
        created = datetime.fromisoformat(sub.created_at)
        timestamp = int(created.timestamp())
        
        embed.add_field(
            name=f"#{sub.id} - {user_name}",
            value=(
                f"Dificuldade: {DIFFICULTY_CONFIG[sub.difficulty]['emoji']} {sub.difficulty.capitalize()}\n"
                f"Categoria: {sub.category.capitalize() if sub.category else 'Não definida'}\n"
                f"Enviado: <t:{timestamp}:R>\n"
                f"Link: [GitHub]({sub.github_url})"
            ),
            inline=False
        )
        
    await interaction.response.send_message(embed=embed, ephemeral=True)

@client.tree.command(name="meus_desafios", description="Histórico dos seus desafios")
async def meus_desafios(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
        
    submissions = db.get_user_submissions(interaction.guild.id, interaction.user.id, limit=10)
    
    if not submissions:
        await interaction.response.send_message("Você ainda não enviou nenhum desafio.", ephemeral=True)
        return
        
    embed = discord.Embed(
        title="📋 Meus Desafios",
        color=discord.Color.blue()
    )
    
    for sub in submissions:
        status_emoji = {
            "PENDING": "⏳",
            "APPROVED": "✅",
            "REJECTED": "❌"
        }.get(sub.status, "❓")
        
        created = datetime.fromisoformat(sub.created_at)
        timestamp = int(created.timestamp())
        
        embed.add_field(
            name=f"{status_emoji} #{sub.id} - {sub.difficulty.capitalize()}",
            value=(
                f"Status: **{sub.status}**\n"
                f"Pontos: {sub.points_awarded}\n"
                f"Data: <t:{timestamp}:R>\n"
                f"Link: [GitHub]({sub.github_url})"
            ),
            inline=False
        )
        
    await interaction.response.send_message(embed=embed, ephemeral=True)

# -------- Ranking e Conquistas --------
@client.tree.command(name="rank", description="Mostra o ranking do servidor")
@app_commands.describe(limite="Quantas pessoas mostrar (3 a 25)")
async def rank(interaction: discord.Interaction, limite: app_commands.Range[int, 3, 25] = 10):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
        
    top = db.get_top(interaction.guild.id, int(limite))
    if not top:
        await interaction.response.send_message("Ainda não tem ninguém no ranking. 🙂")
        return
        
    embed = discord.Embed(
        title="🏆 Ranking de Desafios",
        description="Os melhores programadores do servidor!",
        color=discord.Color.gold()
    )
    
    medals = ["🥇", "🥈", "🥉"]
    for i, (uid, pts) in enumerate(top, start=1):
        user = await get_member_safe(interaction.guild, uid)
        name = user.display_name if user else f"Usuário {uid}"
        
        medal = medals[i-1] if i <= 3 else f"#{i}"
        embed.add_field(
            name=f"{medal} {name}",
            value=f"**{pts}** pontos",
            inline=False
        )
        
    # Adicionar estatísticas
    stats = db.get_server_stats(interaction.guild.id)
    embed.set_footer(text=f"Total de participantes: {stats['total_users']} | Total de desafios: {stats['total_submissions']}")
    
    await interaction.response.send_message(embed=embed)

@client.tree.command(name="conquistas", description="Mostra suas conquistas ou de outro membro")
@app_commands.describe(usuario="Usuário para ver as conquistas (opcional)")
async def conquistas(interaction: discord.Interaction, usuario: Optional[discord.Member] = None):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
        
    target = usuario or interaction.user
    
    achievements = db.get_user_achievements(interaction.guild.id, target.id)
    points = db.get_points(interaction.guild.id, target.id)
    streak = db.get_streak(interaction.guild.id, target.id)
    
    embed = discord.Embed(
        title=f"🏆 Conquistas de {target.display_name}",
        color=discord.Color.gold()
    )
    
    embed.add_field(name="📊 Pontos", value=f"**{points}**", inline=True)
    embed.add_field(name="🔥 Streak", value=f"**{streak.current_streak}** dias", inline=True)
    embed.add_field(name="📈 Recorde", value=f"**{streak.longest_streak}** dias", inline=True)
    
    if achievements:
        achievements_text = ""
        for ach in achievements[:10]:
            unlocked = datetime.fromisoformat(ach["unlocked_at"])
            timestamp = int(unlocked.timestamp())
            achievements_text += f"{ach['icon']} **{ach['name']}** - <t:{timestamp}:R>\n"
        embed.add_field(name="Conquistas Desbloqueadas", value=achievements_text, inline=False)
    else:
        embed.add_field(name="Conquistas", value="Nenhuma conquista ainda. Continue participando!", inline=False)
        
    # Mostrar próximas conquistas
    next_achievements = []
    for ach in ACHIEVEMENTS:
        if not any(a["id"] == ach["id"] for a in achievements):
            next_achievements.append(f"{ach['icon']} {ach['name']} - {ach['description']}")
            
    if next_achievements:
        embed.add_field(
            name="🔜 Próximas Conquistas",
            value="\n".join(next_achievements[:5]),
            inline=False
        )
        
    await interaction.response.send_message(embed=embed)

@client.tree.command(name="buscar", description="Busca informações de um usuário")
@app_commands.describe(usuario="Usuário para buscar")
async def buscar(interaction: discord.Interaction, usuario: discord.Member):
    if not interaction.guild:
        await interaction.response.send_message("Use isso dentro de um servidor.", ephemeral=True)
        return
        
    points = db.get_points(interaction.guild.id, usuario.id)
    streak = db.get_streak(interaction.guild.id, usuario.id)
    achievements = db.get_user_achievements(interaction.guild.id, usuario.id)
    
    # Posição no ranking
    with sqlite3.connect(DB_PATH) as con:
        cur = con.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM scores WHERE guild_id = ? AND points > ?",
            (interaction.guild.id, points)
        )
        rank = cur.fetchone()[0] + 1
        
    embed = discord.Embed(
        title=f"📋 Informações de {usuario.display_name}",
        color=usuario.color
    )
    
    embed.set_thumbnail(url=usuario.display_avatar.url)
    
    embed.add_field(name="📊 Pontos", value=f"**{points}**", inline=True)
    embed.add_field(name="🏆 Ranking", value=f"**#{rank}**", inline=True)
    embed.add_field(name="🔥 Streak", value=f"**{streak.current_streak}** dias", inline=True)
    embed.add_field(name="🏅 Conquistas", value=f"**{len(achievements)}** desbloqueadas", inline=True)
    
    if usuario.activity:
        embed.add_field(name="🎮 Atividade", value=usuario.activity.name, inline=False)
        
    embed.add_field(name="📅 Entrou", value=f"<t:{int(usuario.joined_at.timestamp())}:D>", inline=True)
    embed.add_field(name="📝 Conta criada", value=f"<t:{int(usuario.created_at.timestamp())}:D>", inline=True)
    
    await interaction.response.send_message(embed=embed)

# -------- Utilitários --------
@client.tree.command(name="ajuda", description="Mostra ajuda do bot")
async def ajuda(interaction: discord.Interaction):
    embed = discord.Embed(
        title="🤖 Comandos do Bot de Desafios",
        description="Aqui estão todos os comandos disponíveis:",
        color=discord.Color.blue()
    )
    
    embed.add_field(
        name="📝 **Enviar Desafio**",
        value="`/enviar_desafio` - Envia um desafio para revisão\n"
              "`/meus_desafios` - Histórico dos seus desafios",
        inline=False
    )
    
    embed.add_field(
        name="🏆 **Ranking e Conquistas**",
        value="`/rank` - Mostra o ranking do servidor\n"
              "`/conquistas` - Suas conquistas\n"
              "`/buscar` - Info de outro usuário",
        inline=False
    )
    
    embed.add_field(
        name="⚙️ **Staff**",
        value="`/config` - Configurações do bot\n"
              "`/desafios_pendentes` - Lista desafios pendentes",
        inline=False
    )
    
    embed.set_footer(text="Use os comandos com / para mais informações")
    
    await interaction.response.send_message(embed=embed)

# =========================
# INICIAR BOT
# =========================
if __name__ == "__main__":
    try:
        logger.info("Iniciando bot...")
        client.run(TOKEN)
    except Exception as e:
        logger.critical(f"Erro fatal ao iniciar bot: {e}")
        raise