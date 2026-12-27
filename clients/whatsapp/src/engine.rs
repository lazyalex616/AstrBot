//! One actor owns the account. The desktop and stdio exchange identical requests
//! and responses with this actor, including the same acknowledgements and errors.
use anyhow::{Context, Result, bail, ensure};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    path::PathBuf,
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::sync::mpsc;
use whatsapp_rust::{prelude::*, time, wacore::types::presence::ReceiptType};

use crate::{
    content::{address, download, parse, prepare, quote},
    store::{Message, Store},
};

#[derive(Default, Deserialize)]
#[serde(default)]
struct Request {
    op: String,
    chat: String,
    message_id: String,
    reply_to: String,
    origins: Vec<String>,
    path: String,
    filename: String,
    kind: String,
    text: String,
    mentions: Vec<String>,
    query: String,
    limit: Option<usize>,
    enabled: bool,
    starred: bool,
    expected_me: Option<String>,
    generation: Option<u64>,
    epoch: Option<u64>,
    deadline_ms: Option<u64>,
}

impl Request {
    fn check_origins(&self, db: &Store) -> Result<()> {
        for id in self.origins.iter().chain(std::iter::once(&self.reply_to)) {
            if !id.is_empty() {
                db.get(&self.chat, id)
                    .context("Quoted message is unavailable")?;
            }
        }
        Ok(())
    }

    fn decode(input: Value) -> Result<Self> {
        match input["op"].as_str() {
            Some("pin" | "archive" | "star" | "typing") => {
                ensure!(input["enabled"].is_boolean(), "Missing enabled flag")
            }
            Some("reaction") => ensure!(
                input["text"].is_string(),
                "Specify a reaction or an empty string to remove it"
            ),
            _ => {}
        }
        let req: Self = serde_json::from_value(input).context("Invalid request fields")?;
        req.duration()?;
        Ok(req)
    }

    fn duration(&self) -> Result<Duration> {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)?
            .as_millis() as u64;
        let remaining = self
            .deadline_ms
            .map_or(100_000, |end| end.saturating_sub(now));
        ensure!(remaining > 0, "Request expired before execution");
        Ok(Duration::from_millis(remaining.min(100_000)))
    }

    fn check_identity(&self, status: &Value, actual: &str) -> Result<()> {
        ensure!(
            status["state"] == "online" && !actual.is_empty() && status["me"] == actual,
            "Account is not connected"
        );
        ensure!(
            self.expected_me.as_deref().is_none_or(|me| me == actual)
                && self.generation.is_none_or(|n| status["generation"] == n)
                && self.epoch.is_none_or(|n| status["epoch"] == n),
            "Account or connection changed. Review the destination before retrying"
        );
        Ok(())
    }
}

pub type Output = Arc<dyn Fn(Value) + Send + Sync>;
struct Session {
    db: Store,
    dir: PathBuf,
    status: Mutex<Value>,
    emit: Output,
}

impl Session {
    fn begin(&self, state: &str, generation: u64) {
        let event = json!({"event":"status","state":state,"generation":generation,"me":"","lid":"","qr":"","error":"","expires_at":0});
        *self.status.lock().unwrap() = event.clone();
        (self.emit)(event);
    }

    fn set_state(
        &self,
        generation: u64,
        state: &str,
        client: &Client,
        qr: &str,
        ttl: u64,
        error: &str,
    ) {
        let mut current = self.status.lock().unwrap();
        if current["generation"] != generation || current["state"] == "logged_out" {
            return;
        }
        let address = |jid: Option<Jid>| {
            jid.filter(|_| state == "online")
                .map(|j| j.to_non_ad_string())
                .unwrap_or_default()
        };
        let epoch = current["epoch"].as_u64().unwrap_or_default()
            + u64::from(state == "online" && current["state"] != "online");
        let event = json!({"event":"status","state":state,"epoch":epoch,"me":address(client.pn()),"lid":address(client.lid()),"qr":qr,
            "generation":current["generation"],"expires_at":if ttl>0 { time::now_secs_u64()+ttl } else { 0 },"error":error});
        *current = event.clone();
        (self.emit)(event);
    }

    fn expire_qr(&self, now: u64) {
        let mut status = self.status.lock().unwrap();
        if status["state"] == "qr"
            && status["expires_at"]
                .as_u64()
                .is_some_and(|deadline| deadline <= now)
        {
            status["qr"] = "".into();
            status["state"] = "error".into();
            status["error"] = "QR code expired. Reconnect to request a new code".into();
            (self.emit)(status.clone());
        }
    }

    fn emit_message(&self, message: &Message) -> Result<()> {
        let status = self.status.lock().unwrap();
        if status["state"] == "online" {
            let mut event = serde_json::to_value(message)?;
            event["event"] = "message".into();
            event["me"] = status["me"].clone();
            event["generation"] = status["generation"].clone();
            event["epoch"] = status["epoch"].clone();
            (self.emit)(event);
        }
        Ok(())
    }

    fn publish(&self, row: (Message, Vec<u8>), live: bool) -> Result<()> {
        let m = &row.0;
        let (inserted, recalls) = self.db.insert(std::slice::from_ref(&row), "", true)?;
        for event in recalls {
            self.notify_recall(&event)?;
        }
        if inserted == 0 {
            return Ok(());
        }
        if m.kind == "reaction" {
            self.db
                .update(&m.chat, &m.reply_to, |item| item.reaction = m.text.clone())?;
            (self.emit)(
                json!({"event":"reaction","chat":m.chat,"sender":m.sender,"message_id":m.reply_to,"text":m.text}),
            );
        } else if live {
            if m.reply_to.is_empty() {
                self.emit_message(m)?;
            } else {
                self.emit_message(&self.db.get(&m.chat, &m.message_id)?.0)?;
            }
        } else {
            (self.emit)(json!({"event":"changed","chat":m.chat}));
        }
        Ok(())
    }

    fn revoke(
        &self,
        mut message: Message,
        body: &wa::Message,
        alternate: Option<&str>,
        live: bool,
    ) -> Result<()> {
        let protocol = &body.protocol_message;
        if protocol.r#type != Some(wa::message::protocol_message::Type::REVOKE) {
            return Ok(());
        }
        let Some(id) = protocol.key.id.as_ref().filter(|id| !id.is_empty()) else {
            return Ok(());
        };
        message.kind = "revoke".into();
        message.is_group = message.chat.ends_with("@g.us");
        message.reply_to = id.clone();
        let Some(path) = self.db.revoke(&message, alternate)? else {
            return Ok(());
        };
        self.remove_media(&path);
        if live {
            self.emit_message(&message)?;
        } else {
            self.notify_recall(&message)?;
        }
        Ok(())
    }

    fn notify_recall(&self, message: &Message) -> Result<()> {
        let me = self.db.owner()?;
        let state = self.status.lock().unwrap();
        (self.emit)(
            json!({"event":"recall","kind":"revoke","me":me,"generation":state["generation"],
            "epoch":state["epoch"],"chat":message.chat,"sender":message.sender,"from_me":message.from_me,
            "message_id":message.message_id,"reply_to":message.reply_to,"timestamp":message.timestamp}),
        );
        Ok(())
    }

    fn remove_media(&self, path: &str) {
        if !path.is_empty()
            && let Ok(root) = self.dir.canonicalize()
        {
            let file = PathBuf::from(path);
            let media = root.join("media");
            if file.parent() == Some(media.as_path())
                && media.canonicalize().ok().as_ref() == Some(&media)
                && file
                    .file_stem()
                    .and_then(|n| n.to_str())
                    .and_then(|n| n.strip_prefix("attachment-"))
                    .is_some_and(|s| s.parse::<u64>().is_ok())
            {
                let _ = std::fs::remove_file(file);
            }
        }
    }

    fn event(&self, generation: u64, event: &Event, client: &Client) -> Result<()> {
        let own = [client.pn(), client.lid()]
            .into_iter()
            .flatten()
            .map(|j| j.to_non_ad_string())
            .collect::<Vec<_>>();
        let me = client
            .pn()
            .map(|j| j.to_non_ad_string())
            .unwrap_or_default();
        if self.status.lock().unwrap()["state"] == "logged_out" {
            return Ok(());
        }
        match event {
            Event::Connected(_) => {
                self.db.bind(&me)?;
                self.set_state(generation, "online", client, "", 0, "");
            }
            Event::PairingQrCode(q) => {
                self.set_state(generation, "qr", client, &q.code, q.timeout.as_secs(), "")
            }
            Event::PairSuccess(_) => self.set_state(generation, "connecting", client, "", 0, ""),
            Event::LoggedOut(info) => {
                use whatsapp_rust::wacore::types::events::ConnectFailureReason;
                if info.reason == ConnectFailureReason::LoggedOut {
                    self.db.unlinked()?;
                    self.set_state(
                        generation,
                        "logged_out",
                        client,
                        "",
                        0,
                        "Device was unlinked. Reconnect to pair the same account",
                    );
                } else {
                    self.set_state(
                        generation,
                        "error",
                        client,
                        "",
                        0,
                        "Login refused. Check the account on the phone",
                    );
                }
            }
            Event::TemporaryBan(_) => self.set_state(
                generation,
                "error",
                client,
                "",
                0,
                "Account is temporarily unavailable",
            ),
            Event::PairingQrCodesExhausted(_) => self.set_state(
                generation,
                "error",
                client,
                "",
                0,
                "QR code expired. Reconnect to request a new code",
            ),
            Event::PairError(_) => {
                self.set_state(generation, "error", client, "", 0, "Pairing failed")
            }
            Event::ClientOutdated(_) => self.set_state(
                generation,
                "error",
                client,
                "",
                0,
                "Protocol update required",
            ),
            Event::StreamReplaced(_) => self.set_state(
                generation,
                "error",
                client,
                "",
                0,
                "Another session took over",
            ),
            Event::Disconnected(_) | Event::ConnectFailure(_) => {
                let current = self.status.lock().unwrap().clone();
                if current["state"] != "logged_out" && current["state"] != "error" {
                    self.set_state(
                        generation,
                        "offline",
                        client,
                        "",
                        0,
                        "Connection unavailable",
                    );
                }
            }
            Event::Messages(batch) => {
                let state = self.status.lock().unwrap().clone();
                if me.is_empty() {
                    return Ok(());
                }
                let online =
                    state["state"] == "online" && state["me"] == me && client.is_logged_in();
                self.db.bind(&me)?;
                for entry in batch.iter() {
                    if entry.ephemeral_expiration.unwrap_or(0) > 0 || entry.edit_origin.is_some() {
                        continue;
                    }
                    let i = &entry.info;
                    let m = Message {
                        chat: i.source.chat.to_non_ad_string(),
                        sender: i.source.sender.to_non_ad_string(),
                        from_me: i.source.is_from_me,
                        message_id: i.id.to_string(),
                        name: i.push_name.to_string(),
                        timestamp: i.timestamp.as_secs(),
                        ..Default::default()
                    };
                    let live = online && !i.is_offline && batch.origin == BatchOrigin::Live;
                    if entry.message.protocol_message.is_set() {
                        let alternate = i.source.sender_alt.as_ref().map(|j| j.to_non_ad_string());
                        self.revoke(m, &entry.message, alternate.as_deref(), live)?;
                    } else if let Some(row) = parse(m, &entry.message, &own) {
                        self.publish(row, live)?;
                    }
                }
            }
            Event::HistorySync(sync) => {
                if me.is_empty() {
                    return Ok(());
                }
                self.db.bind(&me)?;
                let mut stream = sync.stream();
                while let Some(conversation) = stream.next_conversation()? {
                    let chat = &conversation.id;
                    if address(chat).is_err() {
                        continue;
                    }
                    for chunk in conversation.messages.chunks(128) {
                        let mut rows = Vec::with_capacity(chunk.len());
                        for (message, body) in chunk.iter().filter_map(|item| {
                            let web = item.message.as_option()?;
                            if web.ephemeral_duration.unwrap_or(0) > 0
                                || web.ignore.unwrap_or(false)
                            {
                                return None;
                            }
                            let key = &web.key;
                            let from_me = key.from_me.unwrap_or(false);
                            let sender = if from_me {
                                me.clone()
                            } else {
                                key.participant
                                    .clone()
                                    .or_else(|| web.participant.clone())
                                    .unwrap_or_else(|| chat.clone())
                            };
                            Some((
                                Message {
                                    chat: chat.clone(),
                                    sender,
                                    from_me,
                                    message_id: key.id.clone()?,
                                    name: web.push_name.clone().unwrap_or_default(),
                                    timestamp: web.message_timestamp?.try_into().ok()?,
                                    starred: web.starred.unwrap_or(false),
                                    ..Default::default()
                                },
                                web.message.as_option()?,
                            ))
                        }) {
                            if body.protocol_message.is_set() {
                                self.revoke(message, body, None, false)?;
                            } else if let Some(row) = parse(message, body, &own) {
                                rows.push(row);
                            }
                        }
                        let (_, recalls) = self.db.insert(
                            &rows,
                            conversation.name.as_deref().unwrap_or_default(),
                            false,
                        )?;
                        for event in recalls {
                            self.notify_recall(&event)?;
                        }
                    }
                }
                (self.emit)(json!({"event":"history","progress":sync.progress()}));
            }
            Event::Receipt(r) => {
                if self.status.lock().unwrap()["me"] != me || me.is_empty() {
                    return Ok(());
                }
                let state = match r.r#type {
                    ReceiptType::Read | ReceiptType::Played => "read",
                    ReceiptType::Delivered => "delivered",
                    _ => return Ok(()),
                };
                let chat = r.source.chat.to_non_ad_string();
                for id in &r.message_ids {
                    let mut changed = false;
                    self.db.update(&chat, id.as_str(), |m| {
                        if m.from_me && m.receipt != "read" && m.receipt != state {
                            m.receipt = state.into();
                            changed = true;
                        }
                    })?;
                    if changed {
                        (self.emit)(
                            json!({"event":"receipt","chat":chat,"message_id":id.as_str(),"state":state}),
                        );
                    }
                }
            }
            Event::ChatPresence(p) if !me.is_empty() && self.status.lock().unwrap()["me"] == me => {
                (self.emit)(
                    json!({"event":"typing","chat":p.source.chat.to_non_ad_string(),
                "sender":p.source.sender.to_non_ad_string(),"state":format!("{:?}",p.state)}),
                )
            }
            _ => {}
        }
        Ok(())
    }

    async fn request(&self, req: Request, client: Option<&Arc<Client>>) -> Result<Value> {
        let chat = req.chat.as_str();
        let id = req.message_id.as_str();
        let op = req.op.as_str();
        let status = self.status.lock().unwrap().clone();
        match op {
            "status" => return Ok(status),
            "chats" => {
                let mut chats = self.db.chats()?;
                if let Some(limit) = req.limit {
                    chats.truncate(limit.min(100));
                }
                return Ok(json!({"chats":chats}));
            }
            "messages" => {
                address(chat)?;
                return Ok(
                    json!({"messages":self.db.messages(chat,&req.query,req.limit.unwrap_or(100),req.starred)?,
                        "query":req.query,"starred":req.starred,"limit":req.limit.unwrap_or(100)}),
                );
            }
            "pin" | "archive" => {
                address(chat)?;
                self.db.update_chat(chat, |c| {
                    if op == "pin" {
                        c.pinned = req.enabled
                    } else {
                        c.archived = req.enabled
                    }
                })?;
                return Ok(json!({}));
            }
            "star" => {
                ensure!(
                    self.db.update(chat, id, |m| m.starred = req.enabled)?,
                    "Unknown message"
                );
                return Ok(json!({}));
            }
            "send" | "groups" | "members" | "reaction" | "download" | "read" | "typing" => (),
            _ => bail!("Unknown operation"),
        }
        let client = client.context("Account is not connected")?;
        ensure!(
            status["state"] == "online" && client.is_logged_in(),
            "Account is not connected"
        );
        let actual = client.pn().context("Missing identity")?.to_non_ad_string();
        req.check_identity(&status, &actual)?;
        let me = status["me"].as_str().context("Missing identity")?;
        self.db.bind(me)?;
        if op == "groups" {
            let groups = client.groups().list_participating().await?;
            let mut items = Vec::new();
            for g in groups {
                let addr = g.id.to_string();
                let title = g.subject.unwrap_or_default();
                self.db.update_chat(&addr, |c| c.name = title.clone())?;
                items.push(json!({"chat":addr,"name":title,"count":g.participant_count}));
            }
            return Ok(json!({"groups":items}));
        }
        let jid = address(chat)?;
        match op {
            "send" => {
                let ctx = quote(&self.db, &jid, &req.reply_to, &req.mentions)?;
                let msg =
                    prepare(client, &req.text, &req.path, &req.kind, &req.filename, ctx).await?;
                // A media upload can outlive a network transition.
                let current = client.pn().context("Missing identity")?.to_non_ad_string();
                req.check_identity(&self.status.lock().unwrap(), &current)?;
                req.duration()?;
                req.check_origins(&self.db)?;
                ensure!(
                    client.is_logged_in() && current == me,
                    "Account is not connected"
                );
                let sent = client.send_message(jid, msg).await?;
                let sent_id = sent.message_id.to_string();
                let m = Message {
                    chat: chat.into(),
                    sender: me.to_owned(),
                    message_id: sent_id.clone(),
                    timestamp: time::now_secs(),
                    from_me: true,
                    receipt: "sent".into(),
                    ..Default::default()
                };
                if let Some(row) = parse(m, &sent.message, &[])
                    && self.publish(row, true).is_err()
                {
                    // The server may already have accepted this ID. Never suggest a resend.
                    return Ok(
                        json!({"message_id":sent_id,"warning":"Sent, but local history could not be updated"}),
                    );
                }
                Ok(json!({"message_id":sent_id}))
            }
            "reaction" => {
                let (original, _) = self.db.get(chat, id)?;
                let sender = address(&original.sender)?;
                let target = MessageRef::new(
                    &jid,
                    MessageId::new(id)?,
                    original.is_group.then_some(&sender),
                    original.from_me,
                )?;
                let sent = client.send_reaction(&target, &req.text).await?;
                self.db.update(chat, id, |m| m.reaction = req.text)?;
                Ok(json!({"message_id":sent.message_id.to_string()}))
            }
            "download" => {
                let (m, wire) = self.db.get(chat, id)?;
                if !m.path.is_empty()
                    && let Ok(path) = PathBuf::from(&m.path).canonicalize()
                    && path.parent() == Some(self.dir.canonicalize()?.join("media").as_path())
                    && path.is_file()
                {
                    return Ok(json!({"path":path}));
                }
                let mut pending = download(client, &self.dir, &m, &wire).await?;
                ensure!(
                    self.db.update(chat, id, |msg| {
                        msg.path = pending.0.to_string_lossy().into_owned()
                    })?,
                    "Message was revoked during download"
                );
                let path = std::mem::take(&mut pending.0);
                Ok(json!({"path":path}))
            }
            "members" => {
                ensure!(chat.ends_with("@g.us"), "Choose a group");
                let group = client.groups().fetch_metadata(&jid).await?;
                let members=group.participants.iter().map(|p| json!({"jid":p.jid.to_non_ad_string(),"name":p.username.as_deref(),"admin":p.is_admin()})).collect::<Vec<_>>();
                Ok(json!({"name":group.subject,"members":members}))
            }
            "typing" => {
                if req.enabled {
                    client.chatstate().send_composing(&jid).await?;
                } else {
                    client.chatstate().send_paused(&jid).await?;
                }
                Ok(json!({}))
            }
            "read" => {
                let mut senders = BTreeMap::<String, Vec<String>>::new();
                let messages = if id.is_empty() {
                    self.db.unread(chat)?
                } else {
                    vec![self.db.get(chat, id)?.0]
                };
                for m in messages {
                    if !m.from_me && m.kind != "revoke" {
                        senders.entry(m.sender).or_default().push(m.message_id);
                    }
                }
                for (sender, ids) in senders {
                    let sender = if chat.ends_with("@g.us") {
                        Some(address(&sender)?)
                    } else {
                        None
                    };
                    client
                        .mark_as_read(
                            &jid,
                            sender.as_ref(),
                            &ids.iter().map(String::as_str).collect::<Vec<_>>(),
                        )
                        .await?;
                    self.db.mark_read(chat, &ids)?;
                }
                Ok(json!({}))
            }
            _ => unreachable!(),
        }
    }
}

pub async fn run(
    dir: PathBuf,
    mut rx: mpsc::Receiver<Value>,
    emit: Output,
    offline: bool,
    closed: impl std::future::Future<Output = ()>,
) -> Result<()> {
    std::fs::create_dir_all(&dir)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let permissions = std::fs::metadata(&dir)?.permissions();
        ensure!(
            permissions.mode() & 0o022 == 0,
            "Use a private profile directory without group or world write access"
        );
    }
    // Arm both SIGINT and SIGTERM before announcing readiness, and keep the
    // same listener alive while uploads, downloads and reconnects are pending.
    let signal = async {
        tokio::select! { _ = shutdown_signal() => (), _ = closed => () }
    };
    tokio::pin!(signal);
    tokio::select! {
        biased;
        _=&mut signal=>return Ok(()),
        _=std::future::ready(())=>{}
    }
    let session = Arc::new(Session {
        db: Store::open(&dir)?,
        dir,
        status: Mutex::new(Value::Null),
        emit: emit.clone(),
    });
    let mut generation = 1_u64;
    let mut clock = tokio::time::interval(Duration::from_secs(1));
    clock.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    loop {
        let device = if offline {
            None
        } else {
            session.db.device_file(generation > 1)?
        };
        let state = if offline {
            "offline"
        } else if device.is_none() {
            "logged_out"
        } else {
            "connecting"
        };
        if generation == 1 {
            session.begin(state, generation);
        }
        let handle = if let Some(filename) = device {
            let storage = SqliteStore::open(
                session
                    .dir
                    .join(filename)
                    .to_str()
                    .context("Invalid profile path")?,
            )
            .await?;
            let handler = session.clone();
            let bot = Bot::builder()
                .with_backend(storage)
                .with_event_delivery(EventDelivery::Ordered { capacity: 2048 })
                .on_event(move |event, client| {
                    let app = handler.clone();
                    async move {
                        let _ = tokio::task::spawn_blocking(move || {
                            if app.status.lock().unwrap()["generation"] != generation {
                                return;
                            }
                            if let Err(e) = app.event(generation, &event, &client) {
                                if matches!(&*event, Event::HistorySync(_) | Event::Receipt(_)) {
                                    (app.emit)(json!({"event":"warning","error":"History or receipt update failed"}));
                                } else {
                                    app.set_state(generation, "error", &client, "", 0, &e.to_string());
                                }
                            }
                        })
                        .await;
                    }
                })
                .build()
                .await?;
            Some(bot.spawn())
        } else {
            None
        };
        let client = handle.as_ref().map(BotHandle::client);
        let reconnect = loop {
            let command = tokio::select! {
                biased;
                _=&mut signal=>break false,
                _=clock.tick()=>{session.expire_qr(time::now_secs_u64());continue;},
                command=rx.recv()=>match command {Some(c)=>c,None=>break false},
            };
            let id = command["id"].clone();
            if !id.is_string() {
                emit(json!({"id":null,"ok":false,"error":"Requests require a string id"}));
                continue;
            }
            let result = match Request::decode(command) {
                Ok(r) if r.op == "stop" || r.op == "reconnect" => {
                    if r.op == "reconnect" {
                        let status = session.status.lock().unwrap();
                        if status["state"] == "online"
                            || r.generation.is_some_and(|g| status["generation"] != g)
                        {
                            emit(json!({"id":id,"ok":true,"data":{"skipped":true}}));
                            continue;
                        }
                    }
                    if r.op == "reconnect" && offline {
                        emit(
                            json!({"id":id,"ok":false,"error":"Restart without --offline to connect"}),
                        );
                        continue;
                    }
                    if r.op == "reconnect" {
                        session.begin(
                            "connecting",
                            generation
                                .checked_add(1)
                                .context("Connection generation exhausted")?,
                        );
                    }
                    emit(json!({"id":id,"ok":true,"data":{}}));
                    break r.op == "reconnect";
                }
                Ok(r) => {
                    let Ok(timeout) = r.duration() else {
                        emit(
                            json!({"id":id,"ok":false,"error":"Request expired before execution"}),
                        );
                        continue;
                    };
                    tokio::select! {
                    biased;
                    _=&mut signal=>break false,
                    reply=tokio::time::timeout(timeout,Box::pin(session.request(r,client.as_ref())))=>match reply {
                        Ok(result)=>result,Err(_)=>Err(anyhow::anyhow!("Operation timed out. Verify delivery before retrying")),
                    },
                    }
                }
                Err(e) => Err(e),
            };
            emit(match result {
                Ok(data) => json!({"id":id,"ok":true,"data":data}),
                Err(e) => json!({"id":id,"ok":false,"error":e.to_string()}),
            });
        };
        drop(client);
        if let Some(handle) = handle {
            let release = handle.client().store_release();
            let report = handle.shutdown().await;
            // An unlink can stop the SDK's automatic reconnect loop before we
            // ask it to shut down. Its completed run is still a valid outcome.
            ensure!(
                report.shutdown.is_clean() && matches!(report.run, BotRunOutcome::Completed(_)),
                "Account shutdown was incomplete"
            );
            if reconnect {
                tokio::time::timeout(Duration::from_secs(12), release.wait())
                    .await
                    .context("Previous account is still closing")?;
            }
        }
        if !reconnect {
            return Ok(());
        }
        generation = generation
            .checked_add(1)
            .context("Connection generation exhausted")?;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const GROUP: &str = "100-200@g.us";
    const ME: &str = "100@lid";
    const FRIEND: &str = "200@lid";

    fn fixture(id: &str, ts: i64, text: &str) -> (Message, Vec<u8>) {
        parse(
            Message {
                chat: GROUP.into(),
                sender: FRIEND.into(),
                message_id: id.into(),
                timestamp: ts,
                ..Default::default()
            },
            &wa::Message::text(text),
            &[],
        )
        .unwrap()
    }

    #[test]
    fn replay_is_local_and_duplicates_never_notify_twice() -> Result<()> {
        let events = Arc::new(Mutex::new(Vec::new()));
        let sink = events.clone();
        let app = Session {
            dir: PathBuf::new(),
            db: Store::memory()?,
            status: Mutex::new(json!({"state":"online","me":ME,"generation":1})),
            emit: Arc::new(move |v| sink.lock().unwrap().push(v)),
        };
        app.publish(fixture("a", 12, "New"), true)?;
        app.publish(fixture("a", 12, "Duplicate"), true)?;
        app.publish(fixture("b", 11, "Earlier"), false)?;
        let events = events.lock().unwrap();
        assert_eq!(events.iter().filter(|e| e["event"] == "message").count(), 1);
        assert_eq!(events[0]["sender"], FRIEND);
        assert_eq!(events[0]["is_group"], true);
        let chats = app.db.chats()?;
        assert_eq!(chats[0].preview, "New");
        assert_eq!(chats[0].unread, 2);
        assert_eq!(
            app.db.messages(GROUP, "earlier", 100, false)?[0].message_id,
            "b"
        );
        Ok(())
    }

    #[test]
    fn quote_addresses_the_original_group_sender_and_new_mentions_only() -> Result<()> {
        let store = Store::memory()?;
        let mut context = wa::ContextInfo::default();
        context.mentioned_jid = vec![ME.into()];
        let body = wa::Message::text_with_context("@100", context);
        let row = parse(
            Message {
                chat: GROUP.into(),
                sender: FRIEND.into(),
                message_id: "abc".into(),
                ..Default::default()
            },
            &body,
            &[ME.into()],
        )
        .unwrap();
        assert!(row.0.mentioned_me);
        store.insert(&[row], "Room", true)?;
        let ctx = quote(&store, &address(GROUP)?, "abc", &[FRIEND.into()])?.unwrap();
        assert_eq!(ctx.stanza_id.as_deref(), Some("abc"));
        assert_eq!(ctx.participant.as_deref(), Some(FRIEND));
        assert_eq!(ctx.mentioned_jid, [FRIEND]);
        assert!(quote(&store, &address("123@g.us")?, "abc", &[]).is_err());
        Ok(())
    }

    #[test]
    fn profile_identity_history_order_and_star_state_survive_edits() -> Result<()> {
        let store = Store::memory()?;
        store.bind(ME)?;
        assert!(store.bind(FRIEND).is_err());
        store.insert(
            &[fixture("1", 20, "hello"), fixture("2", 21, "world")],
            "Room",
            false,
        )?;
        store.update(GROUP, "1", |m| m.starred = true)?;
        assert_eq!(store.messages(GROUP, "", 1, true)?[0].text, "hello");
        assert_eq!(store.messages(GROUP, "", 1, false)?[0].text, "world");
        assert_eq!(store.chats()?[0].unread, 0);
        assert!(address("status@broadcast").is_err());
        assert!(address("123@newsletter").is_err());
        Ok(())
    }

    #[test]
    fn only_original_author_can_revoke_and_replays_do_not_restore_content() -> Result<()> {
        let events = Arc::new(Mutex::new(Vec::new()));
        let sink = events.clone();
        let app = Session {
            dir: PathBuf::new(),
            db: Store::memory()?,
            status: Mutex::new(json!({"state":"online","me":ME,"generation":1})),
            emit: Arc::new(move |v| sink.lock().unwrap().push(v)),
        };
        let row = fixture("target", 100, "original text");
        app.db.insert(std::slice::from_ref(&row), "Room", false)?;
        let ctx = quote(&app.db, &address(GROUP)?, "target", &[])?.unwrap();
        let answer = parse(
            Message {
                chat: GROUP.into(),
                message_id: "reply".into(),
                sender: ME.into(),
                from_me: true,
                timestamp: 102,
                ..Default::default()
            },
            &wa::Message::text_with_context("reply text", ctx),
            &[],
        )
        .unwrap();
        app.db.insert(&[answer], "Room", false)?;
        let mut protocol = wa::Message::default();
        let pm = protocol.protocol_message.get_or_insert_default();
        pm.r#type = Some(wa::message::protocol_message::Type::REVOKE);
        pm.key.get_or_insert_default().id = Some("target".into());
        let mut event = Message {
            chat: GROUP.into(),
            sender: "300@lid".into(),
            message_id: "withdraw".into(),
            timestamp: 105,
            ..Default::default()
        };
        app.revoke(event.clone(), &protocol, None, true)?;
        assert!(app.db.get(GROUP, "target").is_ok());
        event.sender = FRIEND.into();
        app.revoke(event.clone(), &protocol, None, true)?;
        app.revoke(event, &protocol, None, true)?;
        let events = events.lock().unwrap();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0]["event"], "message");
        assert_eq!(events[0]["kind"], "revoke");
        assert_eq!(events[0]["message_id"], "withdraw");
        assert_eq!(events[0]["reply_to"], "target");
        assert_eq!(app.db.insert(&[row], "Room", false)?.0, 0);
        assert!(app.db.get(GROUP, "target").is_err());
        assert!(
            app.db
                .messages(GROUP, "original text", 20, false)?
                .is_empty()
        );
        let (reply, wire) = app.db.get(GROUP, "reply")?;
        assert!(reply.quote.is_empty());
        assert!(wire.context_info().unwrap().quoted_message.is_unset());
        Ok(())
    }

    #[test]
    fn unlink_waits_for_operator_and_preserves_profile_identity() -> Result<()> {
        let store = Store::memory()?;
        store.bind(ME)?;
        assert_eq!(store.device_file(false)?.as_deref(), Some("device.sqlite3"));
        assert_eq!(store.device_file(true)?.as_deref(), Some("device.sqlite3"));
        store.unlinked()?;
        assert!(store.device_file(false)?.is_none());
        assert!(store.device_file(false)?.is_none());
        assert_eq!(
            store.device_file(true)?.as_deref(),
            Some("device-1.sqlite3")
        );
        assert_eq!(
            store.device_file(false)?.as_deref(),
            Some("device-1.sqlite3")
        );
        assert!(store.bind(FRIEND).is_err());
        store.bind(ME)?;
        store.unlinked()?;
        assert_eq!(
            store.device_file(true)?.as_deref(),
            Some("device-2.sqlite3")
        );
        Ok(())
    }

    #[test]
    fn stale_requests_and_non_online_messages_are_rejected() -> Result<()> {
        let request = Request {
            expected_me: Some(ME.into()),
            generation: Some(9),
            ..Default::default()
        };
        let state = json!({"me":ME,"generation":9,"state":"online"});
        request.check_identity(&state, ME)?;
        assert!(request.check_identity(&state, FRIEND).is_err());
        assert!(
            request
                .check_identity(&json!({"me":ME,"generation":10,"state":"online"}), ME)
                .is_err()
        );
        assert!(
            request
                .check_identity(
                    &json!({"me":FRIEND,"generation":9,"state":"online"}),
                    FRIEND
                )
                .is_err()
        );
        let events = Arc::new(Mutex::new(Vec::new()));
        let sink = events.clone();
        let app = Session {
            dir: PathBuf::new(),
            db: Store::memory()?,
            status: Mutex::new(state),
            emit: Arc::new(move |e| sink.lock().unwrap().push(e)),
        };
        let item = fixture("a", 5, "hello").0;
        app.emit_message(&item)?;
        app.begin("connecting", 10);
        app.emit_message(&item)?;
        app.begin("logged_out", 10);
        app.emit_message(&item)?;
        let events = events.lock().unwrap();
        assert_eq!(events.len(), 3);
        assert_eq!(events[0]["me"], ME);
        assert_eq!(events[0]["generation"], 9);
        assert_eq!(events[2]["me"], "");
        Ok(())
    }

    #[test]
    fn expired_qr_is_cleared_once_and_lid_quotes_recognize_the_owner() -> Result<()> {
        let events = Arc::new(Mutex::new(Vec::new()));
        let sink = events.clone();
        let app = Session {
            dir: PathBuf::new(),
            db: Store::memory()?,
            status: Mutex::new(json!({"state":"qr","qr":"example","expires_at":25})),
            emit: Arc::new(move |e| sink.lock().unwrap().push(e)),
        };
        app.expire_qr(24);
        assert!(events.lock().unwrap().is_empty());
        app.expire_qr(25);
        app.expire_qr(26);
        let events = events.lock().unwrap();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0]["state"], "error");
        assert_eq!(events[0]["qr"], "");
        let mut ctx = wa::ContextInfo::default();
        ctx.stanza_id = Some("parent".into());
        ctx.participant = Some(ME.into());
        let body = wa::Message::text_with_context("reply", ctx);
        let m = fixture("answer", 12, "reply").0;
        assert!(
            parse(m.clone(), &body, &["123@s.whatsapp.net".into(), ME.into()])
                .unwrap()
                .0
                .reply_to_me
        );
        assert!(!parse(m, &body, &[FRIEND.into()]).unwrap().0.reply_to_me);
        Ok(())
    }

    #[tokio::test]
    async fn limited_chat_lookup_preserves_order_and_legacy_unbounded_queries() -> Result<()> {
        let app = Session {
            dir: PathBuf::new(),
            db: Store::memory()?,
            status: Mutex::new(json!({"state":"offline"})),
            emit: Arc::new(|_| {}),
        };
        let mut rows = Vec::new();
        for i in 1..=101 {
            let mut row = fixture("id", i, "text");
            row.0.chat = format!("{i}@g.us");
            rows.push(row);
        }
        app.db.insert(&rows, "", false)?;
        for (limit, len) in [(None, 101), (Some(0), 0), (Some(3), 3), (Some(150), 100)] {
            let result = app
                .request(
                    Request {
                        op: "chats".into(),
                        limit,
                        ..Default::default()
                    },
                    None,
                )
                .await?;
            let chats = result["chats"].as_array().unwrap();
            assert_eq!(chats.len(), len);
            if len > 0 {
                assert_eq!(chats[0]["chat"], "101@g.us");
            }
        }
        Ok(())
    }

    #[test]
    fn malformed_mutations_and_expired_requests_are_rejected() {
        for op in ["pin", "archive", "star", "typing", "reaction"] {
            assert!(Request::decode(json!({"op":op})).is_err());
        }
        assert!(Request::decode(json!({"op":"reaction","text":""})).is_ok());
        assert!(Request::decode(json!({"op":"send","deadline_ms":1})).is_err());
        let req = Request {
            epoch: Some(1),
            ..Default::default()
        };
        assert!(
            req.check_identity(&json!({"me":ME,"state":"online","epoch":2}), ME)
                .is_err()
        );
    }

    #[test]
    fn out_of_order_recalls_and_late_quotes_stay_erased() -> Result<()> {
        let db = Store::memory()?;
        let original = fixture("orig", 100, "private body");
        let mut ctx = wa::ContextInfo::default();
        ctx.stanza_id = Some("orig".into());
        *ctx.quoted_message.get_or_insert_default() = wa::Message::text("private body");
        let reply = wa::Message::text_with_context("answer", ctx);
        let mut revoke = fixture("withdraw", 105, "recall").0;
        revoke.reply_to = "orig".into();
        db.revoke(&revoke, None)?;
        let (count, recalls) = db.insert(&[original], "", true)?;
        assert_eq!(count, 0);
        assert_eq!(recalls[0].reply_to, "orig");
        let row = parse(fixture("reply", 110, "answer").0, &reply, &[]).unwrap();
        db.insert(&[row], "", true)?;
        assert!(db.get(GROUP, "orig").is_err());
        let (m, body) = db.get(GROUP, "reply")?;
        assert!(m.quote.is_empty());
        assert!(body.context_info().unwrap().quoted_message.is_unset());
        assert!(!db.update(GROUP, "orig", |m| m.path = "late".into())?);
        Ok(())
    }

    #[test]
    fn unread_batches_advance_and_revoked_batch_inputs_block_unquoted_sends() -> Result<()> {
        let db = Store::memory()?;
        let rows: Vec<_> = (1..=101)
            .map(|i| fixture(&i.to_string(), i, "text"))
            .collect();
        db.insert(&rows, "", true)?;
        let first: Vec<_> = db
            .unread(GROUP)?
            .into_iter()
            .map(|m| m.message_id)
            .collect();
        assert_eq!(first.len(), 100);
        db.mark_read(GROUP, &first)?;
        assert_eq!(db.unread(GROUP)?[0].message_id, "1");
        let req = Request {
            chat: GROUP.into(),
            origins: vec!["1".into(), "2".into()],
            ..Default::default()
        };
        req.check_origins(&db)?;
        let mut event = fixture("recall", 110, "recall").0;
        event.reply_to = "2".into();
        db.revoke(&event, None)?;
        assert!(req.check_origins(&db).is_err());
        Ok(())
    }

    #[test]
    fn read_and_revoke_only_change_the_targeted_unread_counts() -> Result<()> {
        let db = Store::memory()?;
        db.insert(
            &[
                fixture("a", 10, "first"),
                fixture("b", 10, "second"),
                fixture("c", 10, "latest"),
            ],
            "",
            true,
        )?;
        for _ in 0..2 {
            db.mark_read(GROUP, &["b".into()])?;
        }
        assert_eq!(db.chats()?[0].unread, 2);
        let mut recall = fixture("withdraw", 11, "recall").0;
        recall.reply_to = "a".into();
        db.revoke(&recall, None)?;
        let chat = &db.chats()?[0];
        assert_eq!(chat.unread, 1);
        assert_eq!(chat.preview, "latest");
        Ok(())
    }

    #[test]
    fn view_once_and_disappearing_content_stay_out_of_the_index() {
        let mut image = wa::Message::default();
        image.image_message.get_or_insert_default().view_once = Some(true);
        assert!(parse(fixture("id", 5, "message").0, &image, &[]).is_none());
        let mut context = wa::ContextInfo::default();
        context.expiration = Some(3600);
        let message = wa::Message::text_with_context("temporary", context);
        assert!(parse(fixture("id", 5, "message").0, &message, &[]).is_none());
    }
}
