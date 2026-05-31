import os
import asyncio
import sqlite3
import discord
from discord import app_commands
from discord.ext import tasks
from datetime import timedelta, datetime, timezone

TOKEN = os.environ["DISCORD_BOT_TOKEN"]
DB_PATH = os.path.join(os.path.dirname(__file__), "economy.db")
PUNISHMENT_CHANNEL_NAME = "العقوبات"
HOST_LOG_CHANNEL_NAME   = "السجلات"

ROLE_DAAKHILIYA  = 1510438388145324132   # رتبة الداخلية — مخوّلة بإصدار المخالفات
ROLE_IDARA_ULYA  = 1510438357854064811   # رتبة الإدارة العليا — مخوّلة بشحن الرصيد
ROLE_RP_MANAGE   = 1510444170949689456   # رتبة إدارة الرول بلاي (1) — مخوّلة بـ /إنشاء_رول
ROLE_RP_MANAGE2  = 1510445143470117006   # رتبة إدارة الرول بلاي (2) — مخوّلة بـ /إنشاء_رول
ROLE_RP_PLAYER   = 1456352125738160323   # الرول الذي يُعطى للاعب عند الضغط على زر الدخول


def has_role(role_id: int):
    """Check مخصص: يتحقق من امتلاك العضو لرتبة معينة أو صلاحية administrator."""
    def predicate(interaction: discord.Interaction) -> bool:
        if interaction.user.guild_permissions.administrator:
            return True
        return any(r.id == role_id for r in interaction.user.roles)
    return app_commands.check(predicate)


def has_any_role(*role_ids: int):
    """Check مخصص: يقبل أي رتبة من القائمة أو صلاحية administrator."""
    def predicate(interaction: discord.Interaction) -> bool:
        if interaction.user.guild_permissions.administrator:
            return True
        user_role_ids = {r.id for r in interaction.user.roles}
        return bool(user_role_ids & set(role_ids))
    return app_commands.check(predicate)

BAD_WORDS: list[str] = [
    "badword1", "badword2", "slur1", "slur2",
]

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)


# ── قاعدة البيانات ────────────────────────────────────────────────────────────

def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def db_init():
    with db_connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS balances (
                user_id   INTEGER NOT NULL,
                guild_id  INTEGER NOT NULL,
                balance   INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, guild_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS infractions (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     INTEGER NOT NULL,
                guild_id    INTEGER NOT NULL,
                violation   TEXT    NOT NULL,
                fine        INTEGER NOT NULL,
                issued_by   INTEGER NOT NULL,
                issued_at   TEXT    NOT NULL,
                paid        INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.commit()


def db_get_balance(user_id: int, guild_id: int) -> int:
    with db_connect() as conn:
        row = conn.execute(
            "SELECT balance FROM balances WHERE user_id=? AND guild_id=?",
            (user_id, guild_id)
        ).fetchone()
    return row["balance"] if row else 0


def db_add_balance(user_id: int, guild_id: int, amount: int):
    with db_connect() as conn:
        conn.execute("""
            INSERT INTO balances (user_id, guild_id, balance) VALUES (?, ?, ?)
            ON CONFLICT(user_id, guild_id) DO UPDATE SET balance = balance + excluded.balance
        """, (user_id, guild_id, amount))
        conn.commit()


def db_deduct_balance(user_id: int, guild_id: int, amount: int) -> bool:
    with db_connect() as conn:
        row = conn.execute(
            "SELECT balance FROM balances WHERE user_id=? AND guild_id=?",
            (user_id, guild_id)
        ).fetchone()
        current = row["balance"] if row else 0
        if current < amount:
            return False
        conn.execute("""
            INSERT INTO balances (user_id, guild_id, balance) VALUES (?, ?, ?)
            ON CONFLICT(user_id, guild_id) DO UPDATE SET balance = balance - ?
        """, (user_id, guild_id, current - amount, amount))
        conn.commit()
    return True


def db_add_infraction(user_id: int, guild_id: int, violation: str, fine: int, issued_by: int):
    now = datetime.now(timezone.utc).isoformat()
    with db_connect() as conn:
        conn.execute(
            "INSERT INTO infractions (user_id, guild_id, violation, fine, issued_by, issued_at, paid) VALUES (?,?,?,?,?,?,0)",
            (user_id, guild_id, violation, fine, issued_by, now)
        )
        conn.commit()


def db_get_unpaid(user_id: int, guild_id: int) -> list[sqlite3.Row]:
    with db_connect() as conn:
        return conn.execute(
            "SELECT * FROM infractions WHERE user_id=? AND guild_id=? AND paid=0 ORDER BY issued_at",
            (user_id, guild_id)
        ).fetchall()


def db_mark_paid(infraction_id: int):
    with db_connect() as conn:
        conn.execute("UPDATE infractions SET paid=1 WHERE id=?", (infraction_id,))
        conn.commit()


def db_get_overdue(guild_id: int) -> list[sqlite3.Row]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    with db_connect() as conn:
        return conn.execute(
            "SELECT * FROM infractions WHERE guild_id=? AND paid=0 AND issued_at<?",
            (guild_id, cutoff)
        ).fetchall()


# ── بيانات المخالفات ──────────────────────────────────────────────────────────
# الاسم -> (عرض الغرامة، قيمة الغرامة)

INFRACTIONS: dict[str, tuple[str, int]] = {
    "المديور":                                    ("5,000",   5000),
    "سحب جلنط":                                  ("5,000",   5000),
    "فك لوحات بدون تصريح":                      ("35,000",  35000),
    "قطع إشارة":                                 ("20,000",  20000),
    "قيادة بدون رخصة":                           ("5,000",   5000),
    "الصعود فوق الرصيف":                         ("1,500",   1500),
    "عرقلة السير":                               ("10,000",  10000),
    "الالتفاف بدون إشارة":                       ("500",     500),
    "عكس السير":                                 ("50,000",  50000),
    "التشطيف (القيادة بتهور بين المسارات)":     ("5,000",   5000),
    "تغيير اسم اللوحة":                          ("17,000",  17000),
    "تعديل على المركبة بدون تصريح":             ("20,000",  20000),
    "التفحيط":                                   ("20,000",  20000),
    "فك اللوحة الأمامية والخلفية":              ("35,000",  35000),
    "دخول البر بمركبة سيدان":                   ("20,000",  20000),
    "قيادة موتر سبورت بدون تصريح":              ("10,000",  10000),
    "تجاوز السرعة المحددة":                      ("19,000",  19000),
    "إطلاق النار على عسكري":                     ("100,000", 100000),
    "السرعة الجنونية":                           ("50,000",  50000),
    "التكبيس":                                   ("750",     750),
    "الزرة":                                     ("3,000",   3000),
    "عدم احترام عسكري أو مواطن أو إداري":       ("5,000",   5000),
    "الوقوف في مكان غير مخصص":                  ("6,000",   6000),
    "عدم تشغيل الأنوار":                         ("800",     800),
    "عدم تسجيل المركبة":                         ("3,500",   3500),
}

_infraction_choices = [
    app_commands.Choice(name=name, value=name)
    for name in INFRACTIONS
]


# ── مهمة الخلفية — تحصيل المخالفات المتأخرة ─────────────────────────────────

@tasks.loop(hours=1)
async def check_overdue_infractions():
    print("[AutoCollect] فحص المخالفات المتأخرة...")
    for guild in bot.guilds:
        overdue = db_get_overdue(guild.id)
        if not overdue:
            continue
        punishment_channel = discord.utils.get(guild.text_channels, name=PUNISHMENT_CHANNEL_NAME)
        notified: set[int] = set()
        for row in overdue:
            uid = row["user_id"]
            deducted = db_deduct_balance(uid, guild.id, row["fine"])
            db_mark_paid(row["id"])
            if not deducted and uid not in notified and punishment_channel:
                notified.add(uid)
                member = guild.get_member(uid)
                mention = member.mention if member else f"<@{uid}>"
                await punishment_channel.send(
                    f"⚠️ **تنبيه تلقائي من وزارة الداخليه**\n"
                    f"{mention} لم يسدد مخالفاته خلال 24 ساعة ولا يملك رصيداً كافياً.\n"
                    f"🔒 **إيقاف الخدمات وحجز المركبة تلقائياً** حتى تسوية الوضع مع الإدارة."
                )


@check_overdue_infractions.before_loop
async def before_check():
    await bot.wait_until_ready()


# ── الأحداث ───────────────────────────────────────────────────────────────────

@bot.event
async def on_ready():
    db_init()
    bot.add_view(TicketView())
    bot.add_view(CloseTicketView())
    bot.add_view(RoleplayJoinView())
    bot.add_view(AddHostView())
    await tree.sync()
    check_overdue_infractions.start()
    print(f"تم تسجيل الدخول كـ {bot.user} (ID: {bot.user.id})")
    print("تمت مزامنة أوامر السلاش. البوت جاهز.")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    content_lower = message.content.lower()
    for word in BAD_WORDS:
        if word in content_lower:
            await message.delete()
            warn = await message.channel.send(
                f"⚠️ {message.author.mention}، تم حذف رسالتك لاحتوائها على كلمة محظورة."
            )
            await warn.delete(delay=5)
            return


# ── أمر /مخالفة ──────────────────────────────────────────────────────────────

@tree.command(name="مخالفة", description="إصدار مخالفة لعضو وتسجيلها في النظام.")
@has_role(ROLE_DAAKHILIYA)
@app_commands.describe(
    المخالف="العضو المراد إعطاؤه المخالفة",
    اسم_المخالفة="اختر نوع المخالفة",
)
@app_commands.choices(اسم_المخالفة=_infraction_choices)
async def infraction(
    interaction: discord.Interaction,
    المخالف: discord.Member,
    اسم_المخالفة: app_commands.Choice[str],
):
    display_fine, int_fine = INFRACTIONS.get(اسم_المخالفة.value, ("—", 0))
    now = datetime.now(timezone.utc).strftime("%Y/%m/%d - %H:%M")

    db_add_infraction(
        user_id=المخالف.id,
        guild_id=interaction.guild_id,
        violation=اسم_المخالفة.value,
        fine=int_fine,
        issued_by=interaction.user.id,
    )

    message = (
        f"🛑 إشعار رسمي من **وزارة الداخليه**\n"
        f"> **مرحباً {المخالف.mention}**\n"
        f"> نود إبلاغك بأنه تم تسجيل **مخالفة** بحقك في نظام لافانوي تاون.\n"
        f"\n"
        f"📄 **تفاصيل المخالفة:**\n"
        f"• **المخالفة:** {اسم_المخالفة.value}\n"
        f"• **قيمة الغرامة:** 💰 {display_fine} ريال\n"
        f"• **صدرت من:** {interaction.user.mention}\n"
        f"\n"
        f"`صادر عن: وزارة الداخليه  •  التاريخ: {now}`\n"
        f"-# ⏰ يجب تسديد الغرامة خلال 24 ساعة وإلا ستُخصم تلقائياً."
    )
    await interaction.response.send_message(content=message)
    print(f"[مخالفة] {interaction.user} أصدر '{اسم_المخالفة.value}' ({int_fine}) على {المخالف}")


# ── أمر /تسديد_مخالفاتي ──────────────────────────────────────────────────────

class PayView(discord.ui.View):
    def __init__(self, user_id: int, guild_id: int, total: int, infraction_ids: list[int]):
        super().__init__(timeout=60)
        self.user_id = user_id
        self.guild_id = guild_id
        self.total = total
        self.infraction_ids = infraction_ids

    @discord.ui.button(label="✅ تأكيد التسديد", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ هذا الزر مخصص لصاحب الطلب فقط.", ephemeral=True)
            return
        success = db_deduct_balance(self.user_id, self.guild_id, self.total)
        if not success:
            balance = db_get_balance(self.user_id, self.guild_id)
            await interaction.response.edit_message(
                content=(
                    f"❌ **رصيدك غير كافٍ للتسديد.**\n"
                    f"• رصيدك الحالي: **{balance:,}** ريال\n"
                    f"• المبلغ المطلوب: **{self.total:,}** ريال\n"
                    f"تواصل مع الإدارة لتسوية وضعك."
                ),
                view=None
            )
            return
        for inf_id in self.infraction_ids:
            db_mark_paid(inf_id)
        remaining = db_get_balance(self.user_id, self.guild_id)
        await interaction.response.edit_message(
            content=(
                f"✅ **تم تسديد جميع مخالفاتك بنجاح!**\n"
                f"• المبلغ المخصوم: **{self.total:,}** ريال\n"
                f"• رصيدك المتبقي: **{remaining:,}** ريال"
            ),
            view=None
        )

    @discord.ui.button(label="❌ إلغاء", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ هذا الزر مخصص لصاحب الطلب فقط.", ephemeral=True)
            return
        await interaction.response.edit_message(content="↩️ تم إلغاء عملية التسديد.", view=None)


@tree.command(name="تسديد_مخالفاتي", description="اعرض مخالفاتك غير المسددة وسددها من رصيدك.")
async def pay_infractions(interaction: discord.Interaction):
    unpaid = db_get_unpaid(interaction.user.id, interaction.guild_id)
    balance = db_get_balance(interaction.user.id, interaction.guild_id)

    if not unpaid:
        await interaction.response.send_message(
            f"✅ **ليس لديك أي مخالفات غير مسددة.**\n💰 رصيدك الحالي: **{balance:,}** ريال",
            ephemeral=True
        )
        return

    total = sum(row["fine"] for row in unpaid)
    lines, ids = [], []
    for i, row in enumerate(unpaid, 1):
        ts = datetime.fromisoformat(row["issued_at"]).strftime("%Y/%m/%d %H:%M")
        lines.append(f"**{i}.** {row['violation']} — **{row['fine']:,}** ريال *({ts})*")
        ids.append(row["id"])

    status = "✅ رصيدك كافٍ للتسديد." if balance >= total else "❌ رصيدك غير كافٍ — تواصل مع الإدارة."
    msg = (
        f"📋 **مخالفاتك غير المسددة:**\n"
        f"{chr(10).join(lines)}\n\n"
        f"💰 **إجمالي المبلغ:** {total:,} ريال\n"
        f"🏦 **رصيدك الحالي:** {balance:,} ريال\n"
        f"{status}"
    )
    view = PayView(interaction.user.id, interaction.guild_id, total, ids) if balance >= total else None
    await interaction.response.send_message(content=msg, view=view, ephemeral=True)


# ── أمر /نزول_الرواتب ────────────────────────────────────────────────────────

@tree.command(name="نزول_الرواتب", description="صرف راتب لجميع أعضاء رتبة معينة.")
@app_commands.describe(
    الرتبة="الرول المراد صرف الراتب لأعضائه",
    المبلغ="قيمة الراتب بالريال",
)
async def pay_salaries(
    interaction: discord.Interaction,
    الرتبة: discord.Role,
    المبلغ: int,
):
    if not interaction.user.guild_permissions.manage_guild and not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("❌ هذا الأمر للإدارة فقط.", ephemeral=True)
        return
    if المبلغ <= 0:
        await interaction.response.send_message("❌ يجب أن يكون المبلغ أكبر من صفر.", ephemeral=True)
        return

    await interaction.response.defer()

    members = [m for m in الرتبة.members if not m.bot]
    if not members:
        await interaction.followup.send(f"❌ لا يوجد أعضاء في رتبة **{الرتبة.name}**.")
        return

    for member in members:
        db_add_balance(member.id, interaction.guild_id, المبلغ)

    total_paid = len(members) * المبلغ
    now = datetime.now(timezone.utc).strftime("%Y/%m/%d - %H:%M")

    await interaction.followup.send(
        f"💸 **نزول الرواتب — {الرتبة.name}**\n"
        f"• عدد المستفيدين: **{len(members)}** عضو\n"
        f"• راتب الفرد: **{المبلغ:,}** ريال\n"
        f"• إجمالي المصروف: **{total_paid:,}** ريال\n"
        f"`{now}`"
    )
    print(f"[رواتب] {interaction.user} صرف {المبلغ} لـ {len(members)} عضو في رتبة {الرتبة.name}")


# ── أمر /رصيد ────────────────────────────────────────────────────────────────

@tree.command(name="رصيد", description="اعرف رصيدك الحالي ومخالفاتك غير المسددة.")
async def my_balance(interaction: discord.Interaction):
    balance = db_get_balance(interaction.user.id, interaction.guild_id)
    unpaid = db_get_unpaid(interaction.user.id, interaction.guild_id)
    total_owed = sum(r["fine"] for r in unpaid)
    await interaction.response.send_message(
        f"💰 **رصيدك الحالي:** {balance:,} ريال\n"
        f"📋 **مخالفات غير مسددة:** {len(unpaid)} مخالفة — إجمالي {total_owed:,} ريال",
        ephemeral=True
    )


# ── نظام التكت ───────────────────────────────────────────────────────────────

TICKET_TYPES = {
    "شكوى":          ("🔴", "شكوى",  "مرحباً بك في قسم **الشكاوى** 🔴\nيرجى كتابة تفاصيل شكواك بوضوح وسيرد عليك أحد المشرفين في أقرب وقت."),
    "سؤال":          ("🟡", "سؤال",  "مرحباً بك في قسم **الأسئلة** 🟡\nيرجى كتابة سؤالك وسيرد عليك أحد المشرفين في أقرب وقت."),
    "شراكة إعلان":   ("🔵", "اعلان", "مرحباً بك في قسم **الشراكات والإعلانات** 🔵\nيرجى كتابة تفاصيل طلبك وسيتواصل معك المسؤول في أقرب وقت."),
}


class CloseTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="🔒 إغلاق التكت", style=discord.ButtonStyle.danger, custom_id="close_ticket")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = interaction.channel
        await interaction.response.send_message("🔒 سيتم إغلاق التكت خلال 5 ثوان...", ephemeral=False)
        await asyncio.sleep(5)
        try:
            await channel.delete(reason=f"تكت مغلق بواسطة {interaction.user}")
            print(f"[تكت] أُغلق الروم {channel.name} بواسطة {interaction.user}")
        except discord.Forbidden:
            await interaction.followup.send("❌ البوت لا يملك صلاحية حذف هذا الروم.", ephemeral=True)


class TicketSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label="شكوى",         value="شكوى",         emoji="🔴", description="تقديم شكوى للإدارة"),
            discord.SelectOption(label="سؤال",         value="سؤال",         emoji="🟡", description="طرح سؤال على الإدارة"),
            discord.SelectOption(label="شراكة إعلان",  value="شراكة إعلان",  emoji="🔵", description="طلب شراكة أو إعلان"),
        ]
        super().__init__(
            placeholder="اختر نوع التكت الذي ترغب في فتحه...",
            options=options,
            custom_id="ticket_select",
        )

    async def callback(self, interaction: discord.Interaction):
        ticket_type = self.values[0]
        emoji, prefix, welcome_msg = TICKET_TYPES[ticket_type]
        guild = interaction.guild
        member = interaction.user

        channel_name = f"{prefix}-{member.display_name}".lower().replace(" ", "-")[:100]

        existing = discord.utils.get(guild.text_channels, name=channel_name)
        if existing:
            await interaction.response.send_message(
                f"⚠️ لديك تكت مفتوح بالفعل: {existing.mention}", ephemeral=True
            )
            return

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
        }
        for role in guild.roles:
            if role.permissions.kick_members or role.permissions.manage_guild:
                overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)

        category = interaction.channel.category
        ticket_channel = await guild.create_text_channel(
            name=channel_name,
            overwrites=overwrites,
            category=category,
            reason=f"تكت جديد: {ticket_type} — {member}",
        )

        embed = discord.Embed(
            title=f"{emoji} تكت {ticket_type}",
            description=f"{welcome_msg}\n\n> **العضو:** {member.mention}\n> **النوع:** {ticket_type}\n> **الوقت:** {datetime.now(timezone.utc).strftime('%Y/%m/%d - %H:%M')}",
            color=discord.Color.red() if ticket_type == "شكوى" else (discord.Color.yellow() if ticket_type == "سؤال" else discord.Color.blue()),
        )
        embed.set_footer(text="لإغلاق التكت اضغط على الزر أدناه")

        await ticket_channel.send(content=member.mention, embed=embed, view=CloseTicketView())
        await interaction.response.send_message(
            f"✅ تم فتح تكتك: {ticket_channel.mention}", ephemeral=True
        )
        print(f"[تكت] {member} فتح تكت '{ticket_type}' في {ticket_channel.name}")


class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketSelect())


@tree.command(name="تثبيت_التكت", description="تثبيت رسالة التكت في الروم الحالية.")
async def setup_ticket(interaction: discord.Interaction):
    channel = interaction.channel

    embed = discord.Embed(
        title="🎫 نظام التكت — لافانوي تاون",
        description=(
            "مرحباً بك في نظام الدعم والتواصل مع الإدارة.\n\n"
            "**اختر من القائمة أدناه نوع طلبك:**\n\n"
            "🔴 **شكوى** — لتقديم شكوى ضد أحد الأعضاء\n"
            "🟡 **سؤال** — لطرح سؤال على الإدارة\n"
            "🔵 **شراكة إعلان** — لطلب شراكة أو إعلان\n\n"
            "*سيتم إنشاء روم خاص بك يراه الإدارة فقط.*"
        ),
        color=discord.Color.dark_gold(),
    )
    embed.set_footer(text="لافانوي تاون • نظام الدعم الرسمي")

    await channel.send(embed=embed, view=TicketView())
    await interaction.response.send_message("✅ تم تثبيت التكت في هذه الروم بنجاح!", ephemeral=True)
    print(f"[تكت] {interaction.user} ثبّت نظام التكت في #{channel.name}")


# ── نظام الرول بلاي ──────────────────────────────────────────────────────────

is_roleplay_active: bool = False

RP_IMAGE = "https://cdn.discordapp.com/attachments/1456352456362688576/1463644126300868773/Screenshot_20260121_115043_edit_2155724137003799.jpg?ex=69729450&is=697142d0&hm=24c0bebc48c9ce9f907cf5e09c58a7f827f4bd08d993b825fb8a29fe7cb56f43&"

RP_MESSAGE = (
    "**رول بلاي**\n\n"
    "عشان نبدا نحتاج عدد 6+ رول مشدد 8+ رول عادي\n"
    "شدو عشان نلعب مع بعض\n\n"
    "__رجاء قبل الدخول قراءة القوانين‼️\n"
    "<#1456352407859630103>\n"
    "<#1456352403770183801>\n\n"
    "مراجعه مركبات الاداره🚗__\n"
    "<@&1456352125738160323>"
)


class RoleplayJoinView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="🎮 دخول الرول", style=discord.ButtonStyle.success, custom_id="rp_join")
    async def join_rp(self, interaction: discord.Interaction, button: discord.ui.Button):
        role = interaction.guild.get_role(ROLE_RP_PLAYER)
        if role is None:
            await interaction.response.send_message(
                "❌ لم يتم العثور على الرول. تواصل مع الإدارة.", ephemeral=True
            )
            return
        if role in interaction.user.roles:
            await interaction.response.send_message(
                "✅ أنت مسجّل في الرول بلاي بالفعل!", ephemeral=True
            )
            return
        try:
            await interaction.user.add_roles(role, reason="دخول الرول بلاي عبر الزر")
            await interaction.response.send_message(
                f"🎮 **أهلاً بك في الرول بلاي!**\n"
                f"تم منحك رتبة {role.mention} بنجاح.\n"
                f"استمتع باللعب! 🚗",
                ephemeral=True
            )
            print(f"[RP] {interaction.user} انضم للرول بلاي وحصل على {role.name}")
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ البوت لا يملك صلاحية منح الرول. تواصل مع الإدارة.", ephemeral=True
            )


@tree.command(name="إنشاء_رول", description="إرسال رسالة الرول بلاي مع زر الدخول في الروم الحالية.")
@has_any_role(ROLE_RP_MANAGE, ROLE_RP_MANAGE2)
async def create_rp(interaction: discord.Interaction):
    global is_roleplay_active
    is_roleplay_active = True

    embed = discord.Embed(color=discord.Color.from_rgb(255, 140, 0))
    embed.set_image(url=RP_IMAGE)

    await interaction.channel.send(content=RP_MESSAGE, embed=embed, view=RoleplayJoinView())
    await interaction.response.send_message("✅ تم إرسال رسالة الرول بلاي بنجاح!", ephemeral=True)
    print(f"[RP] {interaction.user} أنشأ رسالة الرول بلاي في #{interaction.channel.name} — الجلسة فعالة")


@tree.command(name="إغلاق_الرول", description="إغلاق جلسة الرول بلاي الحالية.")
@has_any_role(ROLE_RP_MANAGE, ROLE_RP_MANAGE2)
async def close_rp(interaction: discord.Interaction):
    global is_roleplay_active
    is_roleplay_active = False
    await interaction.response.send_message("🔒 تم إغلاق جلسة الرول بلاي.", ephemeral=True)
    print(f"[RP] {interaction.user} أغلق جلسة الرول بلاي")


# ── أمر /شحن_رصيد ────────────────────────────────────────────────────────────

@tree.command(name="شحن_رصيد", description="إضافة رصيد لعضو معين (الإدارة العليا فقط).")
@has_role(ROLE_IDARA_ULYA)
@app_commands.describe(
    العضو="العضو المراد شحن رصيده",
    المبلغ="المبلغ المراد إضافته بالريال",
)
async def charge_balance(
    interaction: discord.Interaction,
    العضو: discord.Member,
    المبلغ: int,
):
    if المبلغ <= 0:
        await interaction.response.send_message("❌ يجب أن يكون المبلغ أكبر من صفر.", ephemeral=True)
        return

    db_add_balance(العضو.id, interaction.guild_id, المبلغ)
    new_balance = db_get_balance(العضو.id, interaction.guild_id)
    now = datetime.now(timezone.utc).strftime("%Y/%m/%d - %H:%M")

    await interaction.response.send_message(
        f"✅ **تم شحن الرصيد بنجاح**\n"
        f"• العضو: {العضو.mention}\n"
        f"• المبلغ المضاف: **{المبلغ:,}** ريال\n"
        f"• الرصيد الجديد: **{new_balance:,}** ريال\n"
        f"`{now}`",
        ephemeral=True,
    )
    print(f"[شحن] {interaction.user} شحن {المبلغ} ريال لـ {العضو} — رصيده الجديد: {new_balance}")


# ── نظام الهوست ──────────────────────────────────────────────────────────────

class HostNameModal(discord.ui.Modal, title="إضافة الهوست"):
    account_name = discord.ui.TextInput(
        label="اسم حسابك",
        placeholder="أدخل اسم حسابك هنا...",
        required=True,
        max_length=100,
    )

    async def on_submit(self, interaction: discord.Interaction):
        log_channel = discord.utils.get(
            interaction.guild.text_channels, name=HOST_LOG_CHANNEL_NAME
        )
        now = datetime.now(timezone.utc).strftime("%Y/%m/%d - %H:%M")
        embed = discord.Embed(
            title="📋 تسجيل هوست جديد",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="العضو", value=interaction.user.mention, inline=True)
        embed.add_field(name="اسم الحساب", value=self.account_name.value, inline=True)
        embed.set_footer(text=f"ID: {interaction.user.id}  •  {now}")

        if log_channel:
            await log_channel.send(embed=embed)
        else:
            print(f"[هوست] تحذير: روم '{HOST_LOG_CHANNEL_NAME}' غير موجودة في السيرفر.")

        await interaction.response.send_message(
            f"✅ تم تسجيل اسمك **{self.account_name.value}** بنجاح!", ephemeral=True
        )
        print(f"[هوست] {interaction.user} سجّل اسم الحساب: {self.account_name.value}")


class AddHostView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="➕ إضافة الهوست", style=discord.ButtonStyle.primary, custom_id="add_host")
    async def add_host(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_roleplay_active:
            await interaction.response.send_message("لا يوجد رول حالياً.", ephemeral=True)
            return
        await interaction.response.send_modal(HostNameModal())


@tree.command(name="إضافة_هوست", description="إرسال رسالة تسجيل الهوست في الروم الحالية.")
async def setup_host(interaction: discord.Interaction):
    embed = discord.Embed(
        title="قوانين الرول:",
        description="- ممنوع التفحيط\n- ممنوع السرعة الزائدة\n- عدم تخريب التنظيم",
        color=discord.Color.blurple(),
    )
    await interaction.response.send_message(embed=embed, view=AddHostView())
    print(f"[هوست] {interaction.user} ثبّت نظام الهوست في #{interaction.channel.name}")


# ── معالج الأخطاء ─────────────────────────────────────────────────────────────

@tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        msg = "🚫 **ليس لديك صلاحية لاستخدام هذا الأمر.**\nهذا الأمر مقيّد برتبة معينة فقط."
    else:
        print(f"[خطأ] {error}")
        msg = f"❌ حدث خطأ غير متوقع:\n`{error}`"
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


bot.run(TOKEN)
