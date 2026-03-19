import os
import requests
import uuid
import json
from io import BytesIO
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from werkzeug.utils import secure_filename
from PIL import Image
from datetime import datetime, date, timedelta
import pytz

# 导入自定义模块
from config import (
    config, db, User, GameRecord, GameProgress,
    DAN_ORDER, DAN_INFO, BEIJING_TZ, DAN_WEIGHT,
    ADMIN_PASS, INVITE_PASS, USR_PASS
)

# -------------------------- 初始化Flask应用 --------------------------
app = Flask(__name__)
# 加载配置
app.config.from_object(config)
# 初始化数据库
db.init_app(app)
# 创建上传目录（若不存在）
os.makedirs(config.UPLOAD_FOLDER, exist_ok=True)

@app.template_filter('enumerate')
def jinja2_enumerate(iterable, start=0):
    """让Jinja2支持enumerate过滤器，用法：列表|enumerate(起始值)"""
    return enumerate(iterable, start=start)

# 启动时自动创建数据库表（若不存在）
with app.app_context():
    db.create_all()

# -------------------------- 工具函数（核心业务） --------------------------
# 1. 检查文件后缀是否允许（头像上传）
def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in config.ALLOWED_EXTENSIONS


def get_qq_avatar(qq_num, nickname):
    """
    下载QQ头像并按规则处理（重命名+裁剪200*200）
    :param qq_num: QQ号
    :param nickname: 用户名（用于重命名）
    :return: 处理后的头像文件名
    """
    try:
        # QQ头像公开接口（s=100表示100x100尺寸）
        qq_avatar_url = f"https://q1.qlogo.cn/g?b=qq&nk={qq_num}&s=100"
        response = requests.get(qq_avatar_url, timeout=5)
        response.raise_for_status()  # 抛出HTTP错误

        # 读取图片流
        img = Image.open(BytesIO(response.content))
        # 裁剪为正方形+缩放到200*200（与原有头像逻辑一致）
        img = img.crop((0, 0, min(img.size), min(img.size)))
        img.thumbnail((200, 200))

        # 重命名为{昵称}.jpg（QQ头像默认jpg格式）
        filename = f"{nickname}.jpg"
        filepath = os.path.join(config.UPLOAD_FOLDER, filename)
        img.save(filepath)
        return filename
    except Exception as e:
        print(f"获取QQ头像失败：{e}")
        return "default_icon.png"  # 失败则返回默认头像


# 2. 处理头像上传
def handle_avatar_upload(nickname, file):
    if file and allowed_file(file.filename):
        # 获取后缀
        ext = file.filename.rsplit('.', 1)[1].lower()
        # 重命名为{昵称}.后缀
        filename = f"{nickname}.{ext}"
        # 安全路径
        filepath = os.path.join(config.UPLOAD_FOLDER, filename)
        # 保存并裁剪为200*200正方形
        img = Image.open(file.stream)
        img = img.crop((0, 0, min(img.size), min(img.size)))  # 裁剪正方形
        img.thumbnail((200, 200))  # 缩放到200*200
        img.save(filepath)
        return filename
    # 不符合条件返回默认头像
    return "default_icon.png"


# 3. 计算名次
def calculate_ranks(scores):
    # 生成（分数，索引）的列表，按分数降序排序
    sorted_with_idx = sorted(enumerate(scores), key=lambda x: -x[1])
    # 初始化名次列表
    ranks = [0] * 4
    # 提取排序后的分数
    sorted_scores = [s for _, s in sorted_with_idx]

    # 处理并列逻辑：相同分数赋予相同名次，不同分数按当前排序位置+1定名次
    for i, (idx, score) in enumerate(sorted_with_idx):
        if i == 0:
            ranks[idx] = 1
        elif score == sorted_scores[i - 1]:
            # 与上一名分数相同，名次一致
            ranks[idx] = ranks[sorted_with_idx[i - 1][0]]
        else:
            # 分数不同，名次为当前排序位置+1
            ranks[idx] = i + 1
    return ranks


# 4. 计算单玩家PT（素点/1000 + 名次补正）
def calculate_pt(score, rank, all_ranks):
    # 提取四位名次，判断并列类型
    rank_count = {1: 0, 2: 0, 3: 0, 4: 0}
    for r in all_ranks:
        rank_count[r] += 1
    # 重新统计实际名次分布
    bonus = 0.0
    if rank_count[1] == 2:  # 并列第一（1,1,3,4）
        bonus = 25.0 if rank == 1 else (-15.0 if rank == 3 else -35.0)
    elif rank_count[2] == 2:  # 并列第二（1,2,2,4）
        bonus = 45.0 if rank == 1 else (-5.0 if rank == 2 else -35.0)
    elif rank_count[3] == 2:  # 并列第三（1,2,3,3）
        bonus = 45.0 if rank == 1 else (5.0 if rank == 2 else -25.0)
    else:  # 无并列
        bonus = 45.0 if rank == 1 else (5.0 if rank == 2 else (-15.0 if rank == 3 else -35.0))
    # 计算PT（一位小数）
    pt = round(score / 1000 + bonus - 25.0, 1)
    return pt


# 5. 更新用户段位+段内PT
def update_user_dan(user, game_pt):
    # 段内PT累加本局PT
    user.dan_pt = round(user.dan_pt + game_pt, 1)
    # 升段逻辑
    if user.dan_pt >= user.promote_cond and user.get_dan_index() < 9:  # 未到九段
        new_dan_idx = user.get_dan_index() + 1
        new_dan = DAN_ORDER[new_dan_idx]
        user.dan = new_dan
        user.promote_cond = DAN_INFO[new_dan][0]
        user.dan_pt = DAN_INFO[new_dan][1]
        flash(f"恭喜{user.nickname}升段至{new_dan}！段内PT重置为{user.dan_pt}", "success")
    # 降段逻辑（初段/一段/二段掉段保护）
    elif user.dan_pt < 0:
        if user.dan in ["初段", "一段", "二段"]:
            user.dan_pt = 0.0
            flash(f"{user.nickname}段内PT不足，已重置为0（掉段保护）", "warning")
        else:  # 三段及以上降段
            new_dan_idx = user.get_dan_index() - 1
            new_dan = DAN_ORDER[new_dan_idx]
            user.dan = new_dan
            user.promote_cond = DAN_INFO[new_dan][0]
            user.dan_pt = DAN_INFO[new_dan][1]
            flash(f"{user.nickname}段内PT不足，降段至{new_dan}！段内PT重置为{user.dan_pt}", "danger")


# 6. 统计用户对局数据
def get_user_stats(nickname):
    # 获取该用户所有对局记录
    records = GameRecord.query.all()
    user_records = []
    for r in records:
        for p in r.get_players():
            if p["nickname"] == nickname:
                user_records.append(p)
    # 基础统计
    total_games = len(user_records)
    avg_score = round(sum(p["score"] for p in user_records) / total_games, 0) if total_games > 0 else 0
    avg_rank = round(sum(p["rank"] for p in user_records) / total_games, 1) if total_games > 0 else 0
    avg_pt = round(sum(p["pt"] for p in user_records) / total_games, 1) if total_games > 0 else 0
    # 名次概率（饼图）
    rank_count = {1: 0, 2: 0, 3: 0, 4: 0}
    for p in user_records:
        rank_count[p["rank"]] += 1
    rank_rate = [rank_count[1], rank_count[2], rank_count[3], rank_count[4]]
    # 最近10战名次（折线图，倒序取最新10条）
    last_10_ranks = [p["rank"] for p in user_records[-10:]] if total_games > 0 else []
    # 返回统计结果
    return {
        "total_games": total_games,
        "avg_score": avg_score,
        "avg_rank": avg_rank,
        "avg_pt": avg_pt,
        "rank_rate": rank_rate,
        "last_10_ranks": last_10_ranks
    }


# 7. 统计本月PT排名（月报）
def get_monthly_pt_ranking():

    now = datetime.now(BEIJING_TZ)
    month_start = datetime(now.year, now.month, 1, tzinfo=BEIJING_TZ)
    month_end = datetime(now.year, now.month + 1, 1, tzinfo=BEIJING_TZ) if now.month < 12 else datetime(now.year + 1, 1,
                                                                                                        1,
                                                                                                        tzinfo=BEIJING_TZ)
    # 获取本月所有对局记录
    records = GameRecord.query.filter(GameRecord.game_time >= month_start, GameRecord.game_time < month_end).all()
    # 累加每个用户的PT
    pt_total = {}
    for r in records:
        for p in r.get_players():
            nick = p["nickname"]
            pt = p["pt"]
            if nick in pt_total:
                pt_total[nick] += round(pt, 1)
            else:
                pt_total[nick] = round(pt, 1)
    # 按PT降序排序
    sorted_ranking = sorted(pt_total.items(), key=lambda x: -x[1])
    # 拼接用户头像
    ranking = []
    for nick, pt in sorted_ranking:
        user = User.query.get(nick)
        if user:
            ranking.append({"nickname": nick, "pt_total": pt, "avatar": user.avatar})
    return ranking


# 8. 获取段位排名数据（九段→初段，同段位按段内PT降序）
def get_dan_rank_list():
    # 查询所有用户
    all_users = User.query.all()
    # 排序规则：先按段位权重降序，再按段内PT降序
    sorted_users = sorted(
        all_users,
        key=lambda u: (DAN_WEIGHT[u.dan], u.dan_pt),
        reverse=True
    )
    return sorted_users


# 获取被锁定的玩家昵称（正在进行中的对局）
def get_locked_players():
    ongoing_progress = GameProgress.query.filter(GameProgress.status == "ongoing").all()
    locked_nicks = []
    for progress in ongoing_progress:
        for player in progress.get_players():
            locked_nicks.append(player["nickname"])
    return list(set(locked_nicks))


# -------------------------- 路由 --------------------------
# 根页面：合并口令验证+用户登录
@app.route("/", methods=["GET", "POST"])
def index_verify():
    # 已登录（验证通过+有昵称）直接跳首页
    if session.get("verified") and session.get("nickname"):
        return redirect(url_for("main_index"))

    if request.method == "POST":
        # 获取表单数据
        nickname = request.form.get("nickname", "").strip()
        password = request.form.get("password", "").strip()

        # 第一步：验证入口口令
        if password != USR_PASS:
            flash("入口口令错误！请输入正确口令", "danger")
            return render_template("index_verify.html")

        # 第二步：验证昵称非空
        if not nickname:
            flash("昵称不能为空！", "danger")
            return render_template("index_verify.html")

        # 第三步：验证用户是否存在
        user = User.query.get(nickname)
        if not user:
            # 用户不存在，跳注册页并携带昵称参数（预填）
            flash(f"昵称「{nickname}」未注册！将为您跳转到注册页面", "warning")
            return redirect(url_for("reg", nickname=nickname))

        # 所有验证通过，设置session并跳首页
        session["verified"] = True
        session["nickname"] = nickname
        flash(f"欢迎「{nickname}」登录成功！", "success")
        return redirect(url_for("main_index"))

    # GET请求：展示合并后的登录页面
    return render_template("index_verify.html")


# 首页：
@app.route("/index", methods=["GET", "POST"])
def main_index():
    # 检查登录状态
    nickname = session.get("nickname")
    if not nickname:
        flash("请先登录！", "danger")
        return redirect(url_for("index_verify"))
    user = User.query.get(nickname)
    if not user:
        flash("用户不存在！", "danger")
        return redirect(url_for("index_verify"))

    # 处理头像重新上传
    if request.method == "POST" and request.files.get("avatar"):
        avatar_file = request.files.get("avatar")
        if avatar_file and avatar_file.filename != "":
            user.avatar = handle_avatar_upload(nickname, avatar_file)
            db.session.commit()
            flash("头像上传成功！", "success")
        return redirect(url_for("main_index"))

    # 切换活动状态
    if request.method == "POST" and not request.files.get("avatar"):
        user.active = not user.active
        db.session.commit()
        flash(f"活动状态已切换为：{'开启' if user.active else '关闭'}", "success")
        return redirect(url_for("main_index"))

    # 获取用户统计数据（图表+统计）
    stats = get_user_stats(nickname)

    # 查询该用户参与的所有对局记录详情
    game_records = []
    # 获取所有对局记录并按时间倒序排列
    all_game_records = GameRecord.query.order_by(GameRecord.game_time.desc()).all()
    for record in all_game_records:
        # 提取该对局的所有玩家信息
        players = record.get_players()
        # 检查当前用户是否在该对局中
        user_in_game = any(p["nickname"] == nickname for p in players)
        if user_in_game:
            # 格式化对局时间为北京时间字符串
            game_time = record.game_time.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
            # 整理玩家信息：昵称、分数、PT（无多余提示文字）
            game_players = [
                {
                    "nickname": p["nickname"],
                    "score": p["score"],
                    "pt": p["pt"]
                }
                for p in players
            ]
            game_records.append({
                "game_time": game_time,
                "players": game_players
            })

    return render_template("index.html", user=user, stats=stats, game_records=game_records)


# 注册页：
@app.route('/reg', methods=['GET', 'POST'])
def reg():
    if request.method == 'POST':
        # 1. 获取表单数据
        nickname = request.form.get('nickname').strip()
        invite_code = request.form.get('invite_code').strip()
        qq_num = request.form.get('qq_num').strip()
        avatar_file = request.files.get('avatar')

        # 2. 表单验证
        if not nickname:
            flash('昵称不能为空！', 'danger')
            return redirect(url_for('reg'))
        if not invite_code or invite_code != INVITE_PASS:
            flash('邀请码错误！请输入正确的邀请码', 'danger')
            return redirect(url_for('reg'))
        if User.query.get(nickname):
            flash(f'昵称「{nickname}」已注册！请返回首页登录', 'danger')
            return redirect(url_for('index_verify'))

        # 3. 处理头像（原有逻辑不变）
        if avatar_file and avatar_file.filename != '':
            avatar_filename = handle_avatar_upload(nickname, avatar_file)
        elif qq_num:
            avatar_filename = get_qq_avatar(qq_num, nickname)
        else:
            avatar_filename = 'default_icon.png'

        # 4. 创建新用户
        new_user = User(
            nickname=nickname,
            avatar=avatar_filename
        )
        db.session.add(new_user)
        db.session.commit()

        # 5. 注册成功，跳根登录页
        flash(f'昵称「{nickname}」注册成功！请返回首页登录', 'success')
        return redirect(url_for('index_verify'))

    # GET请求：获取URL中的昵称参数，预填到表单
    pre_nickname = request.args.get('nickname', '')
    return render_template('reg.html', pre_nickname=pre_nickname)

@app.route("/create_game_progress", methods=["POST"])
def create_game_progress():
    selected_nicks = request.json.get("selected_nicks", [])
    if len(selected_nicks) != 4:
        return jsonify({"code": 400, "msg": "必须选择4位玩家"})

    # 获取玩家信息并随机分配座次
    seat_names = ['东', '南', '西', '北']
    users = [User.query.get(nick) for nick in selected_nicks]
    shuffled_users = sorted(users, key=lambda x: uuid.uuid4())  # 随机排序
    players_list = []
    for i, user in enumerate(shuffled_users):
        players_list.append({
            "nickname": user.nickname,
            "seat": seat_names[i],
            "avatar": url_for('static',
                              filename='uploads/' + user.avatar) if user.avatar != 'default_icon.png' else url_for(
                'static', filename='default_icon.png')
        })

    # 创建对局进度记录
    progress_id = str(uuid.uuid4())
    progress = GameProgress(
        id=progress_id,
        status="ongoing"
    )
    progress.set_players(players_list)
    db.session.add(progress)
    db.session.commit()

    return jsonify({
        "code": 200,
        "msg": "创建成功",
        "data": {
            "progress_id": progress_id,
            "players": players_list
        }
    })


# 解散对局
@app.route("/dissolve_game_progress/<progress_id>", methods=["POST"])
def dissolve_game_progress(progress_id):
    progress = GameProgress.query.get(progress_id)
    if not progress or progress.status != "ongoing":
        return jsonify({"code": 400, "msg": "对局不存在或已结束"})

    progress.status = "dissolved"
    db.session.commit()
    return jsonify({"code": 200, "msg": "解散成功"})


# 对局管理页（录入分数、计算PT、更新用户数据）
@app.route("/game", methods=["GET", "POST"])
def game_manage():
    # 获取进行中的对局
    ongoing_progress = GameProgress.query.filter(GameProgress.status == "ongoing").all()
    # 获取活跃且未被锁定的玩家
    locked_nicks = get_locked_players()
    active_users = User.query.filter(User.active == True, ~User.nickname.in_(locked_nicks)).all()

    game_result = None
    current_progress = None  # 当前选中的进行中对局
    progress_id = request.args.get("progress_id")

    # 加载指定的进行中对局
    if progress_id:
        current_progress = GameProgress.query.get(progress_id)
        if not current_progress or current_progress.status != "ongoing":
            flash("对局不存在或已结束", "warning")
            current_progress = None

    # 处理表单提交（录入点数）
    if request.method == "POST":
        progress_id = request.form.get("progress_id")
        if not progress_id:
            flash("无效的对局ID", "danger")
            return redirect(url_for("game_manage"))

        progress = GameProgress.query.get(progress_id)
        if not progress or progress.status != "ongoing":
            flash("对局不存在或已结束", "danger")
            return redirect(url_for("game_manage"))

        # 获取玩家列表和素点
        players = progress.get_players()
        selected_nicks = [p["nickname"] for p in players]
        try:
            scores = [int(request.form.get(f"score_{nick}")) for nick in selected_nicks]
        except:
            flash("素点必须为整数！", "danger")
            return redirect(url_for("game_manage", progress_id=progress_id))

        # 验证素点总和
        if sum(scores) != 100000:
            flash(f"素点总和必须为100000！当前总和：{sum(scores)}", "danger")
            return redirect(url_for("game_manage", progress_id=progress_id))

        # 计算名次和PT
        ranks = calculate_ranks(scores)
        pts = [calculate_pt(scores[i], ranks[i], ranks) for i in range(4)]

        # 创建对局记录
        game_time = datetime.now(BEIJING_TZ)
        while GameRecord.query.get(game_time):
            game_time = game_time + timedelta(microseconds=1)
        record = GameRecord(
            game_time=game_time,
            u1_nickname=selected_nicks[0], u1_rank=ranks[0], u1_score=scores[0], u1_pt=pts[0],
            u2_nickname=selected_nicks[1], u2_rank=ranks[1], u2_score=scores[1], u2_pt=pts[1],
            u3_nickname=selected_nicks[2], u3_rank=ranks[2], u3_score=scores[2], u3_pt=pts[2],
            u4_nickname=selected_nicks[3], u4_rank=ranks[3], u4_score=scores[3], u4_pt=pts[3]
        )
        db.session.add(record)

        # 更新玩家数据
        game_result = []
        for i in range(4):
            nick = selected_nicks[i]
            pt = pts[i]
            rank = ranks[i]
            user = User.query.get(nick)
            user.melon_count += 5
            update_user_dan(user, pt)
            game_result.append({
                "nickname": nick,
                "avatar": user.avatar,
                "dan": user.dan,
                "dan_pt": user.dan_pt,
                "rank": rank,
                "pt": pt,
                "melon_count": user.melon_count
            })

        # 标记对局为已完成
        progress.status = "completed"
        db.session.commit()

        # 刷新对局列表
        ongoing_progress = GameProgress.query.filter(GameProgress.status == "ongoing").all()

    return render_template(
        "game.html",
        active_users=active_users,
        ongoing_progress=ongoing_progress,
        current_progress=current_progress,
        game_result=game_result
    )


# 月报统计页（本月PT总和排名）
@app.route("/monthly_report")
def monthly_report():
    # 获取本月PT排名
    ranking = get_monthly_pt_ranking()
    # 为每个排名项添加统计数据
    for item in ranking:
        stats = get_user_stats(item["nickname"])
        item["stats"] = stats
    return render_template("monthly_report.html", ranking=ranking)

# 段位排名页（新增路由）
@app.route("/ranklist")
def ranklist():
    # 获取段位排名用户列表
    sorted_users = get_dan_rank_list()
    # 为每个用户计算统计数据，组合成包含user和stats的字典
    rank_list = []
    for user in sorted_users:
        stats = get_user_stats(user.nickname)
        rank_list.append({
            "user": user,
            "stats": stats
        })
    return render_template("ranklist.html", rank_list=rank_list)

# 管理端入口：口令验证
@app.route("/manage/verify", methods=["GET", "POST"])
def manage_verify():
    if request.method == "POST":
        password = request.form.get("password", "").strip()
        if password == ADMIN_PASS:
            # 验证通过，记录管理端会话
            session["is_manage"] = True
            return redirect(url_for("manage"))
        else:
            flash("管理端口令错误！", "danger")
    return render_template("manage_verify.html")


# 管理端主页面（用户增删改、对局记录删除）
@app.route("/manage", methods=["GET", "POST"])
def manage():
    # 检查管理端权限
    if not session.get("is_manage"):
        flash("请先验证管理端口令！", "danger")
        return redirect(url_for("manage_verify"))
    # 获取所有用户和对局记录
    all_users = User.query.all()
    all_records = GameRecord.query.order_by(GameRecord.game_time.desc()).all()
    # 处理用户操作：添加/修改/删除
    if request.method == "POST":
        action = request.form.get("action")
        # 添加用户
        if action == "add_user":
            nickname = request.form.get("nickname").strip()
            if not nickname:
                flash("请输入昵称！", "danger")
            elif User.query.get(nickname):
                flash("昵称已存在！", "danger")
            else:
                melon_count = int(request.form.get("melon_count", 0))
                dan = request.form.get("dan", "初段")
                promote_cond = float(request.form.get("promote_cond", DAN_INFO[dan][0]))
                dan_pt = float(request.form.get("dan_pt", DAN_INFO[dan][1]))
                active = request.form.get("active") == "True"
                avatar = request.files.get("avatar")
                user = User(
                    nickname=nickname,
                    melon_count=melon_count,
                    dan=dan,
                    promote_cond=promote_cond,
                    dan_pt=dan_pt,
                    active=active
                )
                # 处理头像
                if avatar and avatar.filename != "":
                    user.avatar = handle_avatar_upload(nickname, avatar)
                db.session.add(user)
                db.session.commit()
                flash(f"用户{nickname}添加成功！", "success")
        # 修改用户
        elif action == "edit_user":
            nickname = request.form.get("nickname").strip()
            user = User.query.get(nickname)
            if not user:
                flash("用户不存在！", "danger")
            else:
                user.melon_count = int(request.form.get("melon_count", user.melon_count))
                user.dan = request.form.get("dan", user.dan)
                user.promote_cond = float(request.form.get("promote_cond", user.promote_cond))
                user.dan_pt = float(request.form.get("dan_pt", user.dan_pt))
                user.active = request.form.get("active") == "True"
                # 处理头像修改
                avatar = request.files.get("avatar")
                if avatar and avatar.filename != "":
                    user.avatar = handle_avatar_upload(nickname, avatar)
                db.session.commit()
                flash(f"用户{nickname}修改成功！", "success")
        # 删除用户
        elif action == "del_user":
            nickname = request.form.get("nickname").strip()
            user = User.query.get(nickname)
            if user:
                db.session.delete(user)
                db.session.commit()
                flash(f"用户{nickname}删除成功！", "success")
            else:
                flash("用户不存在！", "danger")
        # 删除对局记录
        elif action == "del_record":
            game_time_str = request.form.get("game_time")
            # 转换为北京时间datetime
            game_time = datetime.strptime(game_time_str, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=BEIJING_TZ)
            record = GameRecord.query.get(game_time)
            if record:
                db.session.delete(record)
                db.session.commit()
                flash("对局记录删除成功！", "success")
            else:
                flash("对局记录不存在！", "danger")
        return redirect(url_for("manage"))
    return render_template("manage.html", all_users=all_users, all_records=all_records, DAN_ORDER=DAN_ORDER)


# 退出登录/管理端
@app.route("/logout")
def logout():
    session.clear()
    flash("已退出！", "info")
    return redirect(url_for("index_verify"))


@app.route("/api/user/stats")
def get_user_stats_api():
    nickname = request.args.get("nickname")
    if not nickname:
        return jsonify({"code": 400, "msg": "缺少昵称参数"})

    try:
        stats = get_user_stats(nickname)
        return jsonify({
            "code": 200,
            "msg": "success",
            "data": {
                "total_games": stats["total_games"],
                "avg_score": stats["avg_score"],
                "avg_rank": stats["avg_rank"],
                "last_10_ranks": stats["last_10_ranks"]  # 仅返回需要的字段
            }
        })
    except Exception as e:
        return jsonify({"code": 500, "msg": f"获取数据失败：{str(e)}"})

# 确保app能独立运行
if __name__ == "__main__":
    app.run(host='0.0.0.0', port=5000, debug=False)
    User.query.update({User.active: False})