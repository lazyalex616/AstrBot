use crate::{
    content::address,
    engine, runtime,
    store::{Chat, Message},
};
use anyhow::Result;
use chrono::{DateTime, Local};
use eframe::egui::{self, *};
use qrcode::{Color, QrCode};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{Arc, mpsc},
    time::{Duration, Instant},
};

const INK: Color32 = Color32::from_rgb(16, 45, 61);
const SOFT: Color32 = Color32::from_rgb(84, 108, 119);
const ACCENT: Color32 = Color32::from_rgb(0, 101, 88);
const ACTIVE: Color32 = Color32::from_rgb(214, 243, 236);
const SURFACE: Color32 = Color32::from_rgb(243, 248, 249);
const LINE: Color32 = Color32::from_rgb(220, 231, 233);
const WHITE: Color32 = Color32::WHITE;

pub fn show(dir: PathBuf, offline: bool) -> Result<()> {
    let icon = image::load_from_memory(include_bytes!("../app.png"))?.to_rgba8();
    let viewport = ViewportBuilder::default()
        .with_title("AstrWeave · WhatsApp")
        .with_icon(IconData {
            width: icon.width(),
            height: icon.height(),
            rgba: icon.into_raw(),
        })
        .with_inner_size([1090.0, 760.0])
        .with_min_inner_size([410.0, 545.0]);
    let (send, commands) = tokio::sync::mpsc::channel(64);
    let (stop, closed) = tokio::sync::oneshot::channel::<()>();
    let (events, receive) = mpsc::channel();
    let result = eframe::run_native(
        "AstrWeave · WhatsApp",
        eframe::NativeOptions {
            viewport,
            ..Default::default()
        },
        Box::new(move |cc| {
            style(&cc.egui_ctx);
            let ctx = cc.egui_ctx.clone();
            let output: engine::Output = Arc::new(move |value| {
                let _ = events.send(value);
                ctx.request_repaint();
            });
            let thread = std::thread::Builder::new()
                .name("account".into())
                .stack_size(8 * 1024 * 1024)
                .spawn(move || {
                    let result = runtime().and_then(|rt| {
                        rt.block_on(Box::pin(engine::run(
                            dir,
                            commands,
                            output.clone(),
                            offline,
                            async move {
                                let _ = closed.await;
                            },
                        )))
                    });
                    if let Err(e) = result {
                        output(json!({"event":"status","state":"error","error":e.to_string()}));
                    }
                })?;
            let mut app = Desktop {
                send,
                stop: Some(stop),
                receive,
                thread: Some(thread),
                offline,
                status: json!({"state":"connecting"}),
                serial: 0,
                pending: HashMap::new(),
                chats: vec![],
                items: vec![],
                drafts: HashMap::new(),
                current: String::new(),
                filter: String::new(),
                query: String::new(),
                starred: false,
                archived: false,
                count: 100,
                notice: String::new(),
                new_chat: false,
                new_address: String::new(),
                members: None,
                qr: None,
                show_account: false,
                activity: None,
                previews: HashMap::new(),
                refresh: false,
                search_changed: None,
            };
            app.issue(json!({"op":"chats"}));
            Ok(Box::new(app))
        }),
    );
    result.map_err(|e| anyhow::anyhow!("{e}"))
}

fn style(ctx: &Context) {
    let mut fonts = FontDefinitions::default();
    let windows = std::env::var_os("WINDIR")
        .map(PathBuf::from)
        .unwrap_or_default()
        .join("Fonts");
    let candidates = [
        windows.join("msyh.ttc"),
        windows.join("simhei.ttf"),
        PathBuf::from("/System/Library/Fonts/PingFang.ttc"),
        PathBuf::from("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        PathBuf::from("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    ];
    for path in candidates {
        if let Ok(data) = std::fs::read(&path) {
            let mut face = FontData::from_owned(data);
            if path.ends_with("NotoSansCJK-Regular.ttc") {
                face.index = 2;
            }
            fonts.font_data.insert("cjk".into(), Arc::new(face));
            for family in [FontFamily::Proportional, FontFamily::Monospace] {
                let list = fonts.families.entry(family).or_default();
                list.insert(1.min(list.len()), "cjk".into());
            }
            break;
        }
    }
    ctx.set_fonts(fonts);
    ctx.set_visuals(Visuals::light());
    ctx.style_mut(|s| {
        s.spacing.item_spacing = vec2(8., 8.);
        s.spacing.interact_size.y = 30.;
        s.spacing.button_padding = vec2(10., 6.);
        s.text_styles
            .insert(TextStyle::Body, FontId::proportional(15.));
        s.text_styles
            .insert(TextStyle::Button, FontId::proportional(14.));
        s.text_styles
            .insert(TextStyle::Small, FontId::proportional(12.5));
        s.visuals.override_text_color = Some(INK);
        s.visuals.panel_fill = WHITE;
        s.visuals.window_fill = WHITE;
        s.visuals.extreme_bg_color = SURFACE;
        s.visuals.selection.bg_fill = ACTIVE;
        s.visuals.selection.stroke = Stroke::new(1_f32, ACCENT);
        s.visuals.widgets.noninteractive.bg_stroke = Stroke::new(1_f32, LINE);
        s.visuals.widgets.inactive.bg_fill = SURFACE;
        s.visuals.widgets.inactive.weak_bg_fill = SURFACE;
        s.visuals.widgets.inactive.bg_stroke = Stroke::NONE;
        s.visuals.widgets.hovered.bg_fill = ACTIVE;
        s.visuals.widgets.hovered.weak_bg_fill = ACTIVE;
        s.visuals.widgets.hovered.bg_stroke = Stroke::new(1_f32, ACCENT);
        s.visuals.widgets.active.bg_fill = ACTIVE;
        s.visuals.widgets.active.bg_stroke = Stroke::new(1_f32, ACCENT);
        for w in [
            &mut s.visuals.widgets.inactive,
            &mut s.visuals.widgets.hovered,
            &mut s.visuals.widgets.active,
        ] {
            w.corner_radius = CornerRadius::same(8);
        }
    });
}

#[derive(Default)]
struct Draft {
    text: String,
    path: String,
    reply: Option<(String, String)>,
    mentions: Vec<String>,
    document: bool,
}

impl Draft {
    fn attach(&mut self, path: &Path) {
        self.path = path.to_string_lossy().into_owned();
        self.document = false;
    }

    fn reconcile_mentions(&mut self, clear: bool) {
        if clear {
            let tokens: Vec<_> = self
                .mentions
                .iter()
                .map(|jid| format!("@{}", short(jid)))
                .collect();
            self.text = self
                .text
                .split_inclusive(char::is_whitespace)
                .filter(|word| !tokens.iter().any(|token| token == word.trim_end()))
                .collect();
            self.mentions.clear();
        } else {
            self.mentions.retain(|jid| {
                let token = format!("@{}", short(jid));
                self.text.match_indices(&token).any(|(index, _)| {
                    !self.text[index + token.len()..].starts_with(|c: char| c.is_ascii_digit())
                })
            });
        }
    }
}

struct Desktop {
    stop: Option<tokio::sync::oneshot::Sender<()>>,
    send: tokio::sync::mpsc::Sender<Value>,
    receive: mpsc::Receiver<Value>,
    thread: Option<std::thread::JoinHandle<()>>,
    offline: bool,
    status: Value,
    serial: u64,
    pending: HashMap<String, (String, String)>,
    chats: Vec<Chat>,
    items: Vec<Message>,
    drafts: HashMap<String, Draft>,
    current: String,
    filter: String,
    query: String,
    starred: bool,
    archived: bool,
    count: usize,
    notice: String,
    new_chat: bool,
    new_address: String,
    members: Option<Value>,
    qr: Option<QrCode>,
    show_account: bool,
    activity: Option<(String, Instant)>,
    previews: HashMap<String, TextureHandle>,
    refresh: bool,
    search_changed: Option<Instant>,
}

fn label(chat: &Chat) -> &str {
    if chat.name.is_empty() {
        short(&chat.chat)
    } else {
        &chat.name
    }
}
fn short(s: &str) -> &str {
    s.split('@').next().unwrap_or(s)
}
fn clock(ts: i64) -> String {
    let Some(t) = DateTime::from_timestamp(ts, 0) else {
        return String::new();
    };
    let local = t.with_timezone(&Local);
    if ts == 0 {
        String::new()
    } else if local.date_naive() == Local::now().date_naive() {
        local.format("%H:%M").to_string()
    } else {
        local.format("%m/%d").to_string()
    }
}
fn primary(text: &str) -> Button<'_> {
    Button::new(RichText::new(text).color(WHITE).strong())
        .fill(ACCENT)
        .corner_radius(10)
}
fn muted(text: impl Into<String>) -> RichText {
    RichText::new(text).size(13.).color(SOFT)
}

impl Desktop {
    fn sending(&self) -> bool {
        self.pending
            .values()
            .any(|(op, chat)| op == "send" && *chat == self.current)
    }

    fn online(&self) -> bool {
        self.status["state"] == "online"
    }
    fn issue(&mut self, mut request: Value) {
        if self.online() || request["op"] == "reconnect" {
            request["generation"] = self.status["generation"].clone();
            request["epoch"] = self.status["epoch"].clone();
            request["deadline_ms"] = (whatsapp_rust::time::now_millis() + 100_000).into();
            request["expected_me"] = self.status["me"].clone();
        }
        let op = request["op"].as_str().unwrap().to_string();
        let chat = request["chat"].as_str().unwrap_or_default().to_string();
        if matches!(
            op.as_str(),
            "chats" | "messages" | "send" | "groups" | "members" | "read" | "reconnect"
        ) && self.pending.values().any(|(o, c)| *o == op && *c == chat)
        {
            if op == "messages" || op == "chats" {
                self.refresh = true;
            }
            return;
        }
        self.serial += 1;
        let id = self.serial.to_string();
        request["id"] = id.clone().into();
        if self.send.try_send(request).is_err() {
            self.notice = "无法提交操作，请稍后再试或重新打开应用。".into();
        } else {
            self.pending.insert(id, (op, chat));
        }
    }

    fn load(&mut self) {
        if !self.current.is_empty() {
            self.issue(json!({"op":"messages","chat":self.current,"query":self.query,"starred":self.starred,"limit":self.count}));
        }
    }

    fn select(&mut self, jid: String) {
        self.current = jid;
        self.show_account = false;
        self.query.clear();
        self.starred = false;
        self.count = 100;
        self.items.clear();
        self.members = None;
        self.activity = None;
        self.previews.clear();
        self.load();
    }

    fn receive(&mut self, ctx: &Context) {
        while let Ok(event) = self.receive.try_recv() {
            if let Some(id) = event["id"].as_str() {
                let Some((op, chat)) = self.pending.remove(id) else {
                    continue;
                };
                if event["ok"] != true {
                    self.notice = event["error"].as_str().unwrap_or("操作失败").into();
                    continue;
                }
                let data = &event["data"];
                match op.as_str() {
                    "chats" => {
                        if let Ok(items) = serde_json::from_value(data["chats"].clone()) {
                            self.chats = items;
                        }
                    }
                    "messages" => {
                        if self.current == chat
                            && data["query"] == self.query
                            && data["starred"] == self.starred
                            && data["limit"] == self.count
                            && let Ok(items) = serde_json::from_value(data["messages"].clone())
                        {
                            self.items = items;
                        }
                    }
                    "send" => {
                        self.drafts.remove(&chat);
                        self.notice.clear();
                        self.refresh = true;
                        if let Some(warning) = data["warning"].as_str() {
                            self.notice = warning.into();
                        }
                        if self.current == chat {
                            self.query.clear();
                            self.starred = false;
                        }
                    }
                    "members" if self.current == chat => self.members = Some(data.clone()),
                    "download" => {
                        self.notice =
                            format!("已保存到 {}", data["path"].as_str().unwrap_or_default());
                        self.refresh = true;
                    }
                    "reconnect" => self.notice.clear(),
                    _ => self.refresh = true,
                }
                continue;
            }
            match event["event"].as_str().unwrap_or_default() {
                "warning" => self.notice = "本地历史或回执更新失败，请检查资料目录。".into(),
                "status" => {
                    self.qr = event["qr"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .and_then(|s| QrCode::new(s).ok());
                    self.status = event;
                    if self.qr.is_some() {
                        self.show_account = true;
                    }
                    if self.online() {
                        self.show_account = false;
                        self.refresh = true;
                    }
                }
                "typing" if event["chat"] == self.current => {
                    self.activity = if event["state"] == "Paused" {
                        None
                    } else {
                        Some(("正在输入…".into(), Instant::now()))
                    };
                    ctx.request_repaint_after(Duration::from_secs(5));
                }
                "message" | "recall" if event["kind"] == "revoke" => {
                    if let Some(chat) = event["chat"].as_str() {
                        if chat == self.current {
                            self.previews.clear();
                        }
                        if let Some(d) = self.drafts.get_mut(chat)
                            && d.reply.as_ref().is_some_and(|r| event["reply_to"] == r.0)
                        {
                            d.reply = None;
                        }
                    }
                    self.refresh = true;
                }
                "receipt" if event["chat"] != self.current => (),
                "message" | "receipt" | "reaction" | "changed" | "history" => self.refresh = true,
                _ => (),
            }
        }
        if self.qr.is_some()
            && self.status["expires_at"].as_u64().unwrap_or_default()
                <= whatsapp_rust::time::now_secs_u64()
        {
            self.qr = None;
            self.status["state"] = "error".into();
            self.status["qr"] = "".into();
            self.status["error"] = "二维码已过期，请重新连接。".into();
        }
        if self.refresh
            && !self
                .pending
                .values()
                .any(|(o, _)| o == "messages" || o == "chats")
        {
            self.refresh = false;
            self.issue(json!({"op":"chats"}));
            self.load();
        }
        if self
            .search_changed
            .is_some_and(|t| t.elapsed() >= Duration::from_millis(200))
        {
            self.search_changed = None;
            self.load();
        }
    }

    fn status_text(&self) -> &str {
        if self.offline {
            return "离线浏览";
        }
        match self.status["state"].as_str() {
            Some("online") => "已连接",
            Some("qr") => "扫码配对",
            Some("connecting") => "连接中",
            Some("logged_out") => "已取消关联",
            Some("offline") => "连接中断",
            _ => "连接失败",
        }
    }

    fn sidebar(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            ui.heading(RichText::new("会话").size(24.).strong());
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.add(primary("＋ 新对话")).clicked() {
                    self.new_chat = true;
                }
            });
        });
        ui.horizontal(|ui| {
            let text = if let Some(jid) = self.status["me"].as_str().filter(|s| !s.is_empty()) {
                format!("{}  ·  {}", self.status_text(), short(jid))
            } else {
                self.status_text().to_owned()
            };
            if ui
                .add(
                    Button::new(RichText::new(text).color(if self.online() {
                        ACCENT
                    } else {
                        SOFT
                    }))
                    .frame(false),
                )
                .clicked()
            {
                self.show_account = true;
            }
            if self.online() && ui.button("同步群聊").clicked() {
                self.issue(json!({"op":"groups"}));
            }
        });
        ui.add(
            TextEdit::singleline(&mut self.filter)
                .hint_text("查找姓名、群名或号码")
                .desired_width(f32::INFINITY)
                .margin(10),
        );
        let archived = self.chats.iter().filter(|c| c.archived).count();
        ui.horizontal(|ui| {
            ui.selectable_value(&mut self.archived, false, "收件箱");
            ui.selectable_value(&mut self.archived, true, format!("已归档  {archived}"));
        });
        ui.separator();
        let mut chosen = None;
        let query = self.filter.trim().to_lowercase();
        ScrollArea::vertical()
            .id_salt("chats")
            .auto_shrink([false, false])
            .show(ui, |ui| {
                let mut shown = 0;
                for chat in &self.chats {
                    if chat.archived != self.archived
                        || (!query.is_empty()
                            && !chat.name.to_lowercase().contains(&query)
                            && !chat.chat.contains(&query)
                            && !chat.preview.to_lowercase().contains(&query))
                    {
                        continue;
                    }
                    shown += 1;
                    let title = label(chat);
                    let (rect, response) =
                        ui.allocate_exact_size(vec2(ui.available_width(), 68.), Sense::click());
                    let p = ui.painter();
                    let selected = chat.chat == self.current && !self.show_account;
                    if selected || response.hovered() {
                        p.rect_filled(rect, 12, if selected { ACTIVE } else { SURFACE });
                    }
                    let avatar = rect.left_center() + vec2(28., 0.);
                    let group = chat.chat.ends_with("@g.us");
                    p.circle_filled(
                        avatar,
                        19.,
                        if group {
                            Color32::from_rgb(215, 224, 251)
                        } else {
                            Color32::from_rgb(187, 231, 220)
                        },
                    );
                    p.text(
                        avatar,
                        Align2::CENTER_CENTER,
                        title.chars().next().unwrap_or('?'),
                        FontId::proportional(18.),
                        INK,
                    );
                    let name = if chat.pinned {
                        format!("★  {title}")
                    } else {
                        title.to_owned()
                    };
                    let label_rect =
                        Rect::from_min_max(rect.min + vec2(57., 8.), rect.max - vec2(52., 5.));
                    let clipped = p.with_clip_rect(label_rect.intersect(ui.clip_rect()));
                    clipped.text(
                        label_rect.min + vec2(0., 3.),
                        Align2::LEFT_TOP,
                        name,
                        FontId::proportional(16.),
                        INK,
                    );
                    let preview = if self
                        .drafts
                        .get(&chat.chat)
                        .is_some_and(|d| !d.text.is_empty() || !d.path.is_empty())
                    {
                        "[草稿]"
                    } else if chat.preview.is_empty() && group {
                        "群聊"
                    } else {
                        &chat.preview
                    };
                    clipped.text(
                        label_rect.min + vec2(0., 30.),
                        Align2::LEFT_TOP,
                        preview,
                        FontId::proportional(13.5),
                        SOFT,
                    );
                    p.text(
                        rect.right_top() + vec2(-10., 14.),
                        Align2::RIGHT_TOP,
                        clock(chat.timestamp),
                        FontId::proportional(12.),
                        SOFT,
                    );
                    if chat.unread > 0 {
                        let at = rect.right_bottom() - vec2(21., 20.);
                        p.circle_filled(at, 11., ACCENT);
                        p.text(
                            at,
                            Align2::CENTER_CENTER,
                            chat.unread.min(99),
                            FontId::proportional(12.),
                            WHITE,
                        );
                    }
                    if response.clicked() {
                        chosen = Some(chat.chat.clone());
                    }
                }
                if shown == 0 {
                    ui.add_space(30.);
                    ui.vertical_centered(|ui| {
                        ui.label(muted(if !query.is_empty() {
                            "没有找到会话"
                        } else if self.archived {
                            "暂无归档会话"
                        } else {
                            "暂无会话"
                        }));
                    });
                }
            });
        if let Some(chat) = chosen {
            self.select(chat);
        }
    }
    fn welcome(&mut self, ui: &mut Ui) {
        let compact = ui.available_width() < 540.;
        ui.add_space((ui.available_height() * 0.12).min(78.));
        ui.vertical_centered(|ui| {
            ui.heading(RichText::new("AstrWeave").size(30.).color(INK).strong());
            ui.label(muted("WhatsApp  ·  个人消息"));
            ui.add_space(16.);
            if self.online() {
                ui.heading("已关联设备");
                ui.label(self.status["me"].as_str().unwrap_or_default());
                ui.add_space(22.);
                if ui.add(primary("发起新对话")).clicked() {
                    self.new_chat = true;
                }
                if ui.button("同步群聊列表").clicked() {
                    self.issue(json!({"op":"groups"}));
                }
            } else if let Some(qr) = &self.qr {
                ui.heading("关联手机上的 WhatsApp");
                ui.label("在手机上打开「已关联设备」，选择「关联设备」");
                ui.label("扫描下方二维码，完成后会自动显示会话。");
                let modules = qr.width();
                let scale = (ui.available_width().min(308.) / (modules + 8) as f32)
                    .floor()
                    .max(1.);
                let (rect, _) = ui
                    .allocate_exact_size(Vec2::splat(scale * (modules + 8) as f32), Sense::hover());
                let p = ui.painter();
                p.rect_filled(rect, 6, WHITE);
                for y in 0..modules {
                    for x in 0..modules {
                        if qr[(x, y)] == Color::Dark {
                            let at = rect.min + vec2((x + 4) as f32, (y + 4) as f32) * scale;
                            p.rect_filled(
                                Rect::from_min_size(at, Vec2::splat(scale)),
                                0,
                                Color32::BLACK,
                            );
                        }
                    }
                }
                let left = self.status["expires_at"]
                    .as_u64()
                    .unwrap_or_default()
                    .saturating_sub(whatsapp_rust::time::now_secs_u64());
                ui.label(muted(format!("二维码将在 {left} 秒后过期")));
                ui.ctx().request_repaint_after(Duration::from_secs(1));
            } else {
                ui.heading(self.status_text());
                if self.offline {
                    ui.label(muted(if compact {
                        "选择会话查看本地记录"
                    } else {
                        "从左侧选择会话，查看此账号保存在本机的消息。"
                    }));
                } else {
                    if self.status["state"] == "connecting" {
                        ui.spinner();
                    }
                    if let Some(error) = self.status["error"].as_str().filter(|s| !s.is_empty()) {
                        ui.label(error);
                    }
                    ui.add_space(12.);
                    if self.send.is_closed() {
                        ui.label("客户端已停止，请关闭窗口后重新打开。");
                    } else if ui.add(primary("重新连接")).clicked() {
                        self.issue(json!({"op":"reconnect"}));
                    }
                }
            }
            if compact || self.show_account {
                ui.add_space(14.);
                if ui.button("返回会话").clicked() {
                    self.show_account = false;
                    self.current.clear();
                }
            }
        });
    }

    fn heading(&mut self, ui: &mut Ui, compact: bool) {
        let chat = self
            .chats
            .iter()
            .find(|c| c.chat == self.current)
            .cloned()
            .unwrap_or_else(|| Chat {
                chat: self.current.clone(),
                ..Default::default()
            });
        let group = self.current.ends_with("@g.us");
        ui.horizontal(|ui| {
            if compact && ui.button("‹ 会话").clicked() {
                self.select(String::new());
                return;
            }
            ui.vertical(|ui| {
                ui.set_max_width((ui.available_width() - 116.).max(110.));
                ui.add(Label::new(RichText::new(label(&chat)).size(19.).strong()).truncate());
                let detail = if let Some((state, t)) = &self.activity
                    && t.elapsed() < Duration::from_secs(5)
                {
                    state.as_str()
                } else if group {
                    "群聊"
                } else {
                    short(&self.current)
                };
                ui.label(muted(detail));
            });
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                ui.menu_button("更多", |ui| {
                    if ui
                        .button(if chat.pinned {
                            "取消置顶"
                        } else {
                            "置顶"
                        })
                        .clicked()
                    {
                        self.issue(json!({"op":"pin","chat":self.current,"enabled":!chat.pinned}));
                        ui.close();
                    }
                    if ui
                        .button(if chat.archived {
                            "移回收件箱"
                        } else {
                            "归档"
                        })
                        .clicked()
                    {
                        self.issue(
                            json!({"op":"archive","chat":self.current,"enabled":!chat.archived}),
                        );
                        self.select(String::new());
                        ui.close();
                    }
                    if ui.button("复制会话地址").clicked() {
                        ui.ctx().copy_text(chat.chat.clone());
                        ui.close();
                    }
                    if ui
                        .add_enabled(self.online(), Button::new("发送已读回执"))
                        .clicked()
                    {
                        self.issue(json!({"op":"read","chat":self.current}));
                        ui.close();
                    }
                    if group
                        && ui
                            .add_enabled(self.online(), Button::new("群成员与提及"))
                            .clicked()
                    {
                        self.issue(json!({"op":"members","chat":self.current}));
                        ui.close();
                    }
                });
                if chat.unread > 0 && self.online() && ui.button("已读").clicked() {
                    self.issue(json!({"op":"read","chat":self.current}));
                }
            });
        });
        ui.horizontal(|ui| {
            let search = ui.add(
                TextEdit::singleline(&mut self.query)
                    .hint_text("搜索此会话  Ctrl+F")
                    .margin(8)
                    .desired_width((ui.available_width() - 83.).max(100.)),
            );
            if ui.input_mut(|i| i.consume_key(Modifiers::COMMAND, Key::F)) {
                search.request_focus();
            }
            if search.changed() {
                self.search_changed = Some(Instant::now());
                ui.ctx().request_repaint_after(Duration::from_millis(240));
            }
            if ui.selectable_label(self.starred, "★ 星标").clicked() {
                self.starred = !self.starred;
                self.load();
            }
        });
    }

    fn timeline(&mut self, ui: &mut Ui) {
        let sending = self.sending();
        let mut action = None;
        let mut reply = None;
        let mut preview = None;
        let width = ui.available_width();
        ScrollArea::vertical().id_salt(("messages",&self.current)).stick_to_bottom(true).auto_shrink([false,false]).show(ui,|ui|{
            if self.items.len()>=self.count && self.count<2000 && ui.button("加载更早的消息").clicked(){self.count=(self.count+100).min(2000);self.refresh=true;}
            if self.items.is_empty() {
                ui.add_space(48.);
                ui.vertical_centered(|ui|{
                    ui.label(muted(if self.query.is_empty() && !self.starred {"暂无本地消息"} else {"没有符合条件的消息"}));
                });
            }
            let mut day=String::new();
            for m in &self.items {
                let date=DateTime::from_timestamp(m.timestamp,0).map(|t|t.with_timezone(&Local).format("%Y 年 %m 月 %d 日").to_string()).unwrap_or_default();
                if date!=day {
                    day=date;
                    ui.add_space(5.);
                    ui.vertical_centered(|ui|{ui.label(muted(&day));});
                }
                let layout=if m.from_me {Layout::right_to_left(Align::TOP)} else {Layout::left_to_right(Align::TOP)};
                ui.with_layout(layout,|ui|{
                    let preferred = if m.from_me {
                        let line = |s:&str| ui.painter().layout_no_wrap(s.chars().take(110).collect(), FontId::proportional(15.5),INK).size().x;
                        let caption = line(&m.text).max(line(&m.filename)).max(line(&m.quote)+85.);
                        let media=if self.previews.contains_key(&m.path) {320.}else{0.};
                        caption.max(192.).max(media)
                    } else {f32::INFINITY};
                    Frame::new().fill(if m.from_me {ACTIVE} else {WHITE}).inner_margin(Margin::symmetric(13,9)).corner_radius(13).show(ui,|ui|{
                        ui.set_max_width((width*0.74).clamp(150.,590.).min(preferred));
                        ui.with_layout(Layout::top_down(Align::Min),|ui|{
                            ui.spacing_mut().item_spacing.y=4.;
                            if m.is_group && !m.from_me {
                                let sender=if m.name.is_empty(){short(&m.sender)}else{&m.name};
                                ui.label(RichText::new(sender).color(ACCENT).strong().size(13.));
                            }
                            if m.kind=="revoke" {
                                ui.label(muted("消息已撤回"));
                                return;
                            }
                            if !m.reply_to.is_empty() && m.kind!="reaction" {
                                let who=self.chats.iter().find(|c|c.chat==m.reply_sender).map(label).unwrap_or_else(||short(&m.reply_sender));
                                ui.label(muted(format!("▏ {who}  {}",if m.quote.is_empty(){"引用消息"}else{&m.quote})));
                            }
                            if m.kind=="reaction" {
                                ui.label(muted(format!("回应  {}",m.text)));
                            } else if matches!(m.kind.as_str(),"image"|"video"|"audio"|"sticker"|"document") {
                                let file=if m.filename.is_empty() {m.kind.as_str()} else {m.filename.as_str()};
                                ui.label(RichText::new(file).strong());
                                if m.path.is_empty() {
                                    if ui.add_enabled(self.online(),Button::new("下载附件")).clicked(){
                                        action=Some(json!({"op":"download","message_id":m.message_id,"chat":m.chat}));
                                    }
                                } else {
                                    if let Some(texture)=self.previews.get(&m.path) {
                                        ui.add(egui::Image::new(texture).max_width(ui.available_width().min(310.)).max_height(260.));
                                    } else if matches!(m.kind.as_str(),"image"|"sticker") && ui.button("预览").clicked(){preview=Some(m.path.clone());}
                                    if ui.button("复制本地路径").clicked(){ui.ctx().copy_text(m.path.clone());}
                                    if self.online() && ui.button("重新获取附件").clicked(){
                                        action=Some(json!({"op":"download","message_id":m.message_id,"chat":m.chat}));
                                    }
                                }
                            }
                            if !m.text.is_empty() && m.kind!="reaction" {ui.add(Label::new(RichText::new(&m.text).size(15.5)).wrap().selectable(true));}
                            let receipt=match m.receipt.as_str() {"read"=>"已读","delivered"=>"已送达","sent"=>"已发送",_=>""};
                            let stamp=DateTime::from_timestamp(m.timestamp,0).map(|t|t.with_timezone(&Local).format("%H:%M").to_string()).unwrap_or_default();
                            ui.horizontal(|ui|{
                                ui.label(muted(format!("{}{}  {} {}",if m.starred {"★ "} else {""},m.reaction,stamp,receipt)));
                                if ui.add_enabled(!sending,Button::new("回复").small()).clicked(){reply=Some((m.message_id.clone(),m.summary()));}
                                ui.menu_button("···",|ui|{
                                    if ui.button("复制内容").clicked(){ui.ctx().copy_text(m.text.clone());ui.close();}
                                    if ui.button(if m.starred{"取消星标"}else{"添加星标"}).clicked(){
                                        action=Some(json!({"op":"star","chat":m.chat,"message_id":m.message_id,"enabled":!m.starred}));ui.close();
                                    }
                                    ui.add_enabled_ui(self.online(),|ui|{
                                        for (title,emoji) in [("赞同","👍"),("喜欢","❤️"),("笑脸","😂"),("感谢","🙏"),("移除回应","")] {
                                            if ui.button(title).clicked(){action=Some(json!({"op":"reaction","chat":m.chat,"message_id":m.message_id,"text":emoji}));ui.close();}
                                        }
                                    });
                                });
                            });
                        });
                    });

                });
            }
        });
        if let Some(value) = action {
            self.issue(value);
        }
        if let Some(item) = reply {
            self.drafts.entry(self.current.clone()).or_default().reply = Some(item);
        }
        if let Some(path) = preview {
            match thumbnail(&path) {
                Ok(image) => {
                    if self.previews.len() >= 12 {
                        self.previews.clear();
                    }
                    self.previews.insert(
                        path,
                        ui.ctx()
                            .load_texture("preview", image, TextureOptions::LINEAR),
                    );
                }
                Err(_) => self.notice = "无法预览此文件。可复制本地路径查看原文件。".into(),
            }
        }
    }

    fn composer(&mut self, ui: &mut Ui) {
        let online = self.online();
        let busy = self.sending();
        let mut action = None;
        let mut mention = false;
        ui.add_enabled_ui(!busy,|ui|{
            let draft=self.drafts.entry(self.current.clone()).or_default();
            if ui.input(|i| i.raw.dropped_files.len() > 1) {
                self.notice = "一次只能选择一个附件，请重新拖放。".into();
            } else if let Some(file)=ui.input(|i|i.raw.dropped_files.first().and_then(|f|f.path.clone())){
                if busy { self.notice = "发送中，请在完成后拖放附件。".into(); }
                else { draft.attach(&file); }
            }
            if let Some((_,caption))=&draft.reply {
                let caption=caption.clone();
                ui.horizontal(|ui|{
                    if ui.small_button("取消引用").clicked(){draft.reply=None;}
                    ui.add(Label::new(muted(caption)).truncate());
                });
            }
            if !draft.mentions.is_empty() {
                ui.horizontal_wrapped(|ui|{
                    if ui.small_button("清除提及").clicked(){draft.reconcile_mentions(true);}
                    for who in &draft.mentions{ui.label(muted(format!("@{}",short(who))));}
                });
            }
            if !draft.path.is_empty() {
                ui.horizontal(|ui|{
                    if ui.small_button("移除附件").clicked(){draft.path.clear();draft.document=false;}
                    ui.checkbox(&mut draft.document,"作为文件");
                    ui.add(Label::new(muted(Path::new(&draft.path).file_name().unwrap_or_default().to_string_lossy())).truncate());
                });
            }
            ui.horizontal(|ui|{
                if ui.button("附件").clicked() && let Some(path)=rfd::FileDialog::new().pick_file(){draft.attach(&path);}
                if self.current.ends_with("@g.us") && ui.add_enabled(online,Button::new("@")).clicked(){mention=true;}
                let response=ui.add(TextEdit::multiline(&mut draft.text).desired_rows(2).margin(9).desired_width((ui.available_width()-94.).max(92.)).hint_text(if online {"输入消息，Shift+Enter 换行"}else{"当前离线，可先写草稿"}).return_key(KeyboardShortcut::new(Modifiers::SHIFT,Key::Enter)));
                let enter=response.has_focus() && ui.input_mut(|i|i.consume_key(Modifiers::NONE,Key::Enter));
                if response.changed() {draft.reconcile_mentions(false);}
                let ready=online&&!busy&&(!draft.text.trim().is_empty()||!draft.path.is_empty());
                if ui.add_enabled(ready,primary(if busy{"发送中"}else{"发送"})).clicked() || (ready&&enter){
                    action=Some(json!({"op":"send","chat":self.current,"path":draft.path,"text":draft.text,
                        "kind":if draft.document{"document"}else{""},
                        "reply_to":draft.reply.as_ref().map(|r|r.0.as_str()).unwrap_or_default(),"mentions":draft.mentions}));
                }
            });
        });
        if mention {
            self.issue(json!({"op":"members","chat":self.current}));
        }
        if let Some(action) = action {
            self.issue(action);
        }
    }

    fn dialogs(&mut self, ctx: &Context) {
        if self.new_chat {
            let mut open = true;
            Window::new("发起新对话")
                .collapsible(false)
                .resizable(false)
                .anchor(Align2::CENTER_CENTER, Vec2::ZERO)
                .open(&mut open)
                .show(ctx, |ui| {
                    ui.label("输入含国家码的手机号，或粘贴群聊地址");
                    let field = ui.add(
                        TextEdit::singleline(&mut self.new_address)
                            .desired_width(304.)
                            .hint_text("+ 国家码 手机号")
                            .margin(9),
                    );
                    field.request_focus();
                    let mut jid = self.new_address.trim().to_owned();
                    if !jid.contains('@') {
                        jid.retain(|c| !c.is_whitespace() && !matches!(c, '+' | '-' | '(' | ')'));
                        jid.push_str("@s.whatsapp.net");
                    }
                    let valid = address(&jid).is_ok();
                    if !self.new_address.is_empty() && !valid {
                        ui.label(muted("请检查号码或会话地址"));
                    }
                    if ui.add_enabled(valid, primary("打开对话")).clicked()
                        || (valid && ui.input(|i| i.key_pressed(Key::Enter)))
                    {
                        self.select(jid);
                        self.new_address.clear();
                        self.new_chat = false;
                    }
                });
            self.new_chat &= open;
        }
        if let Some(group) = self.members.as_ref() {
            let mut open = true;
            let mut mention = None;
            Window::new("群成员")
                .open(&mut open)
                .collapsible(false)
                .default_width(318.)
                .show(ctx, |ui| {
                    ui.heading(group["name"].as_str().unwrap_or_default());
                    ScrollArea::vertical().max_height(400.).show(ui, |ui| {
                        for p in group["members"].as_array().into_iter().flatten() {
                            let jid = p["jid"].as_str().unwrap_or_default();
                            let name = p["name"].as_str().unwrap_or_else(|| short(jid));
                            ui.horizontal(|ui| {
                                if ui
                                    .add_enabled(!self.sending(), Button::new("提及"))
                                    .clicked()
                                {
                                    mention = Some(jid.to_string());
                                }
                                ui.label(name);
                                if p["admin"] == true {
                                    ui.label(muted("管理员"));
                                }
                            });
                        }
                    });
                });
            if let Some(jid) = mention {
                let draft = self.drafts.entry(self.current.clone()).or_default();
                if !draft.mentions.contains(&jid) {
                    draft.text.push_str(&format!("@{} ", short(&jid)));
                    draft.mentions.push(jid);
                }
                open = false;
            }
            if !open {
                self.members = None;
            }
        }
    }
}

fn thumbnail(path: &str) -> Result<ColorImage> {
    let mut reader = image::ImageReader::open(path)?.with_guessed_format()?;
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(8192);
    limits.max_image_height = Some(8192);
    limits.max_alloc = Some(96 * 1024 * 1024);
    reader.limits(limits);
    let img = reader.decode()?.thumbnail(620, 520).to_rgba8();
    Ok(ColorImage::from_rgba_unmultiplied(
        [img.width() as usize, img.height() as usize],
        &img,
    ))
}

impl eframe::App for Desktop {
    fn update(&mut self, ctx: &Context, _frame: &mut eframe::Frame) {
        self.receive(ctx);
        if ctx.input_mut(|i| i.consume_key(Modifiers::COMMAND, Key::Q)) {
            ctx.send_viewport_cmd(ViewportCommand::Close);
        }
        let compact = ctx.screen_rect().width() < 760.;
        let side = !compact || (self.current.is_empty() && !self.show_account);
        let padded = || {
            Frame::new()
                .fill(WHITE)
                .inner_margin(Margin::symmetric(16, 14))
        };
        if !self.notice.is_empty() {
            TopBottomPanel::bottom("notice")
                .frame(
                    Frame::new()
                        .fill(Color32::from_rgb(255, 241, 210))
                        .inner_margin(10),
                )
                .show(ctx, |ui| {
                    ui.horizontal_wrapped(|ui| {
                        if ui.button("关闭").clicked() {
                            self.notice.clear();
                        }
                        ui.label(&self.notice);
                    });
                });
        }
        if side {
            if compact {
                CentralPanel::default()
                    .frame(padded())
                    .show(ctx, |ui| self.sidebar(ui));
                self.dialogs(ctx);
                return;
            }
            SidePanel::left("sidebar")
                .resizable(true)
                .default_width(307.)
                .width_range(274.0..=382.0)
                .frame(padded())
                .show(ctx, |ui| self.sidebar(ui));
        }
        if self.current.is_empty() || self.show_account {
            CentralPanel::default()
                .frame(padded().fill(SURFACE))
                .show(ctx, |ui| {
                    ScrollArea::vertical()
                        .auto_shrink([false, false])
                        .show(ui, |ui| self.welcome(ui));
                });
        } else {
            TopBottomPanel::top("header")
                .frame(padded())
                .show(ctx, |ui| self.heading(ui, compact));
            TopBottomPanel::bottom("compose")
                .frame(padded())
                .show(ctx, |ui| self.composer(ui));
            CentralPanel::default()
                .frame(padded().fill(SURFACE))
                .show(ctx, |ui| self.timeline(ui));
        }
        self.dialogs(ctx);
    }

    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn draft_edits_cannot_retain_hidden_mentions_or_attachment_flags() {
        let mut draft = Draft {
            text: "@123 @1234 hello".into(),
            mentions: vec!["123@lid".into(), "1234@lid".into()],
            document: true,
            ..Default::default()
        };
        draft.text = "@1234 hello".into();
        draft.reconcile_mentions(false);
        assert_eq!(draft.mentions, ["1234@lid"]);
        draft.reconcile_mentions(true);
        assert_eq!(draft.text, "hello");
        draft.attach(Path::new("new.jpg"));
        assert!(!draft.document);
    }
}
