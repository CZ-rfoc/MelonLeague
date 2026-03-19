import os
from datetime import datetime, timedelta
import pytz
import json
from flask_sqlalchemy import SQLAlchemy


# 初始化SQLAlchemy，操作SQLite数据库
db = SQLAlchemy()

# 项目根目录
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
#登录密码与邀请码(部署时要改）
ADMIN_PASS      = "admin"
INVITE_PASS     = "invite"
USR_PASS        = "user"

class Config:
    # Flask密钥
    SECRET_KEY = "mahjong_site_2026_melon_rfocrfoc"
    # SQLite数据库路径（自动创建在根目录）
    SQLALCHEMY_DATABASE_URI = f"sqlite:///{os.path.join(BASE_DIR, 'mahjong.db')}"
    # 关闭SQLAlchemy修改跟踪
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # 头像上传目录
    UPLOAD_FOLDER = os.path.join(BASE_DIR, "static/uploads")
    # 最大上传文件大小（2MB）
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024
    # 允许的头像后缀
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg"}
    # 会话过期时间（24小时）
    PERMANENT_SESSION_LIFETIME = timedelta(days=1)

# 开发环境配置（直接使用）
config = Config()

# -------------------------- 核心常量（段位/升段条件/初始段内PT） --------------------------
DAN_ORDER = ["初段", "一段", "二段", "三段", "四段", "五段", "六段", "七段", "八段", "九段"]
DAN_INFO = {
    "初段": (100.0, 50.0),
    "一段": (200.0, 100.0),
    "二段": (300.0, 150.0),
    "三段": (400.0, 200.0),
    "四段": (500.0, 250.0),
    "五段": (600.0, 300.0),
    "六段": (800.0, 400.0),
    "七段": (1000.0, 500.0),
    "八段": (1200.0, 600.0),
    "九段": (10000.0, 0.0)
}
BEIJING_TZ = pytz.timezone("Asia/Shanghai")

# 段位权重字典
DAN_WEIGHT = {
    '九段': 9, '八段': 8, '七段': 7, '六段': 6, '五段': 5,
    '四段': 4, '三段': 3, '二段': 2, '一段': 1, '初段': 0
}

# -------------------------- 数据库模型 --------------------------
# 用户表
class User(db.Model):
    __tablename__ = "user"
    nickname = db.Column(db.String(50), primary_key=True, comment="用户昵称")
    melon_count = db.Column(db.Integer, default=0, comment="积分个数")
    dan = db.Column(db.String(10), default="初段", comment="段位（初段-九段）")
    promote_cond = db.Column(db.Float, default=DAN_INFO["初段"][0], comment="升段条件")
    dan_pt = db.Column(db.Float, default=DAN_INFO["初段"][1], comment="段内PT")
    active = db.Column(db.Boolean, default=False, comment="活动状态（True/False）")
    avatar = db.Column(db.String(100), default="default_icon.png", comment="头像文件名")

    def get_dan_index(self):
        return DAN_ORDER.index(self.dan)

# 对局记录表
class GameRecord(db.Model):
    __tablename__ = "game_record"
    game_time = db.Column(db.DateTime, primary_key=True, default=lambda: datetime.now(BEIJING_TZ), comment="对局时间")
    u1_nickname = db.Column(db.String(50), comment="玩家1昵称")
    u1_rank = db.Column(db.Integer, comment="玩家1名次")
    u1_score = db.Column(db.Integer, comment="玩家1素点")
    u1_pt = db.Column(db.Float, comment="玩家1PT")

    u2_nickname = db.Column(db.String(50), comment="玩家2昵称")
    u2_rank = db.Column(db.Integer, comment="玩家2名次")
    u2_score = db.Column(db.Integer, comment="玩家2素点")
    u2_pt = db.Column(db.Float, comment="玩家2PT")

    u3_nickname = db.Column(db.String(50), comment="玩家3昵称")
    u3_rank = db.Column(db.Integer, comment="玩家3名次")
    u3_score = db.Column(db.Integer, comment="玩家3素点")
    u3_pt = db.Column(db.Float, comment="玩家3PT")

    u4_nickname = db.Column(db.String(50), comment="玩家4昵称")
    u4_rank = db.Column(db.Integer, comment="玩家4名次")
    u4_score = db.Column(db.Integer, comment="玩家4素点")
    u4_pt = db.Column(db.Float, comment="玩家4PT")

    def get_players(self):
        return [
            {"nickname": self.u1_nickname, "rank": self.u1_rank, "score": self.u1_score, "pt": self.u1_pt},
            {"nickname": self.u2_nickname, "rank": self.u2_rank, "score": self.u2_score, "pt": self.u2_pt},
            {"nickname": self.u3_nickname, "rank": self.u3_rank, "score": self.u3_score, "pt": self.u3_pt},
            {"nickname": self.u4_nickname, "rank": self.u4_rank, "score": self.u4_score, "pt": self.u4_pt}
        ]

# 新增：游戏进度表
class GameProgress(db.Model):
    __tablename__ = "game_progress"
    id = db.Column(db.String(36), primary_key=True, comment="对局唯一ID（UUID）")
    players = db.Column(db.Text, comment="4位玩家座次信息（JSON格式：[{nickname, seat, avatar}, ...]）")
    create_time = db.Column(db.DateTime, default=lambda: datetime.now(BEIJING_TZ), comment="创建时间")
    status = db.Column(db.String(20), default="ongoing",
                       comment="状态：ongoing(进行中)/completed(已完成)/dissolved(已解散)")

    # 序列化玩家信息
    def get_players(self):
        return json.loads(self.players) if self.players else []

    # 更新玩家信息
    def set_players(self, players_list):
        self.players = json.dumps(players_list, ensure_ascii=False)