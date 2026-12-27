use crate::store::{Message, Store};
use anyhow::{Context, Result, bail, ensure};
use std::{
    io::{Read, Write},
    path::{Path, PathBuf},
};
use whatsapp_rust::{
    download::{DownloadLimits, Downloadable, MediaType},
    media,
    prelude::*,
    time,
    wacore::proto_helpers::build_quote_context_with_info,
};

const MAX_BYTES: u64 = 64 * 1024 * 1024;

pub fn address(input: &str) -> Result<Jid> {
    let (user, domain) = input
        .split_once('@')
        .context("A WhatsApp JID is required")?;
    ensure!(
        matches!(domain, "s.whatsapp.net" | "g.us" | "lid")
            && !user.is_empty()
            && user.len() <= 48
            && user
                .split('-')
                .all(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
            && (domain == "g.us" || !user.contains('-')),
        "Invalid chat address"
    );
    Ok(input.parse()?)
}

pub fn parse(mut m: Message, wire: &wa::Message, own: &[String]) -> Option<(Message, Vec<u8>)> {
    if m.message_id.is_empty()
        || address(&m.chat).is_err()
        || wire.is_view_once()
        || wire.get_ephemeral_expiration().is_some()
    {
        return None;
    }
    m.is_group = m.chat.ends_with("@g.us");
    let body = wire.get_base_message();
    m.text = body
        .text_content()
        .or_else(|| body.get_caption())
        .unwrap_or_default()
        .to_string();
    let (kind, mime) = if let Some(img) = body.image_message.as_option() {
        ("image", img.mimetype.clone())
    } else if let Some(video) = body.video_message.as_option() {
        ("video", video.mimetype.clone())
    } else if let Some(audio) = body.audio_message.as_option() {
        ("audio", audio.mimetype.clone())
    } else if let Some(doc) = body.document_message.as_option() {
        m.filename = doc.file_name.clone().unwrap_or_default();
        ("document", doc.mimetype.clone())
    } else if let Some(sticker) = body.sticker_message.as_option() {
        ("sticker", sticker.mimetype.clone())
    } else if let Some(loc) = body.location_message.as_option() {
        m.text = format!(
            "{} {}, {}",
            loc.name.as_deref().unwrap_or(""),
            loc.degrees_latitude?,
            loc.degrees_longitude?
        );
        ("location", None)
    } else if let Some(contact) = body.contact_message.as_option() {
        m.text = contact.display_name.clone().unwrap_or_default();
        ("contact", None)
    } else if let Some(reaction) = body.reaction_message.as_option() {
        m.reply_to = reaction.key.id.clone()?;
        m.text = reaction.text.clone().unwrap_or_default();
        ("reaction", None)
    } else if !m.text.is_empty() {
        ("text", None)
    } else {
        return None;
    };
    m.kind = kind.to_owned();
    m.mime = mime.unwrap_or_default();
    if let Some(c) = body.context_info() {
        m.mentions = c.mentioned_jid.clone();
        m.mentioned_me = m
            .mentions
            .iter()
            .filter_map(|s| s.parse::<Jid>().ok())
            .any(|jid| own.contains(&jid.to_non_ad_string()));
        m.reply_to = c.stanza_id.clone().unwrap_or_default();
        m.reply_sender = c.participant.clone().unwrap_or_default();
        m.reply_to_me = !m.reply_to.is_empty()
            && m.reply_sender
                .parse::<Jid>()
                .is_ok_and(|j| own.contains(&j.to_non_ad_string()));
        if let Some(quoted) = c.quoted_message.as_option() {
            if quoted.is_view_once() || quoted.get_ephemeral_expiration().is_some() {
                return Some((m, without_quote(body)));
            }
            m.quote = quoted
                .text_content()
                .or_else(|| quoted.get_caption())
                .unwrap_or_default()
                .chars()
                .take(200)
                .collect();
        }
    }
    Some((m, wire.encode_to_vec()))
}

pub fn without_quote(body: &wa::Message) -> Vec<u8> {
    let mut base = body.get_base_message().clone();
    if let Some(mut ctx) = base.context_info().cloned() {
        ctx.quoted_message = MessageField::none();
        base.set_context_info(ctx);
    }
    base.encode_to_vec()
}

pub fn quote(
    db: &Store,
    chat: &Jid,
    id: &str,
    mentions: &[String],
) -> Result<Option<wa::ContextInfo>> {
    let mut context = if !id.is_empty() {
        let (m, original) = db.get(&chat.to_string(), id)?;
        build_quote_context_with_info(id, &address(&m.sender)?, chat, chat, &original)
    } else if !mentions.is_empty() {
        wa::ContextInfo::default()
    } else {
        return Ok(None);
    };
    for jid in mentions {
        address(jid)?;
        ensure!(!jid.ends_with("@g.us"), "Mention an individual");
        context.mentioned_jid.push(jid.to_owned());
    }
    Ok(Some(context))
}

pub async fn prepare(
    client: &Client,
    text: &str,
    path: &str,
    kind: &str,
    filename: &str,
    ctx: Option<wa::ContextInfo>,
) -> Result<wa::Message> {
    ensure!(text.len() <= 65536, "Message exceeds 64 KiB");
    if path.is_empty() {
        ensure!(!text.trim().is_empty(), "Enter a message or attach a file");
        return Ok(match ctx {
            Some(c) => wa::Message::text_with_context(text, c),
            None => wa::Message::text(text),
        });
    }
    let file = PathBuf::from(path);
    ensure!(file.is_absolute(), "Use an absolute attachment path");
    let mime = mime_guess::from_path(&file)
        .first_or_octet_stream()
        .to_string();
    let name = if filename.is_empty() {
        &file
    } else {
        Path::new(filename)
    }
    .file_name()
    .context("Invalid filename")?
    .to_string_lossy()
    .into_owned();
    let media_type = match kind {
        "image" => MediaType::Image,
        "video" => MediaType::Video,
        "audio" => MediaType::Audio,
        "document" => MediaType::Document,
        "" if mime.starts_with("image/") => MediaType::Image,
        "" if mime.starts_with("video/") => MediaType::Video,
        "" if mime.starts_with("audio/") && text.is_empty() => MediaType::Audio,
        "" => MediaType::Document,
        _ => bail!("Unsupported attachment type"),
    };
    ensure!(
        !matches!(media_type, MediaType::Audio) || text.is_empty(),
        "Audio has no caption. Send as a document or send the text separately"
    );
    let data = tokio::task::spawn_blocking(move || -> Result<Vec<u8>> {
        ensure!(file.is_file(), "Attachment is not a regular file");
        let mut data = Vec::new();
        std::fs::File::open(file)?
            .take(MAX_BYTES + 1)
            .read_to_end(&mut data)?;
        ensure!(
            !data.is_empty() && data.len() as u64 <= MAX_BYTES,
            "Attachment must be between 1 byte and 64 MiB"
        );
        Ok(data)
    })
    .await??;
    let upload = client.upload(data, media_type, Default::default()).await?;
    let ctx = ctx.map(Box::new);
    Ok(match media_type {
        MediaType::Image => {
            let mut opts = media::ImageOptions::default()
                .with_caption(text)
                .with_mimetype(mime);
            opts.context_info = ctx;
            media::image_message(upload, opts)
        }
        MediaType::Video => {
            let mut opts = media::VideoOptions::default()
                .with_caption(text)
                .with_mimetype(mime);
            opts.context_info = ctx;
            media::video_message(upload, opts)
        }
        MediaType::Audio => {
            let mut opts = media::AudioOptions::default().with_mimetype(mime);
            opts.context_info = ctx;
            media::audio_message(upload, opts)
        }
        _ => {
            let mut opts = media::DocumentOptions::default()
                .with_caption(text)
                .with_mimetype(mime)
                .with_file_name(name);
            opts.context_info = ctx;
            media::document_message(upload, opts)
        }
    })
}

/// A cancelled blocking task drops its result even if the writer finished later.
pub struct PendingMedia(pub PathBuf);

impl Drop for PendingMedia {
    fn drop(&mut self) {
        if !self.0.as_os_str().is_empty() {
            let _ = std::fs::remove_file(&self.0);
        }
    }
}

pub async fn download(
    client: &Client,
    dir: &Path,
    m: &Message,
    wire: &wa::Message,
) -> Result<PendingMedia> {
    let body = wire.get_base_message();
    let file: &dyn Downloadable = match m.kind.as_str() {
        "image" => &*body.image_message,
        "sticker" => &*body.sticker_message,
        "video" => &*body.video_message,
        "audio" => &*body.audio_message,
        "document" => &*body.document_message,
        _ => bail!("Message has no downloadable attachment"),
    };
    let bytes = client
        .download(file, DownloadLimits::new(MAX_BYTES + 1024, MAX_BYTES))
        .await?;
    let root = dir.canonicalize()?;
    let dir = root.join("media");
    std::fs::create_dir_all(&dir)?;
    let dir = dir.canonicalize()?;
    ensure!(dir.parent() == Some(root.as_path()), "Invalid directory");
    // A remote filename is display metadata only. Never use it as a path or launch it.
    let ext = match m.mime.split(';').next().unwrap_or_default() {
        "image/jpeg" => "jpg",
        "image/png" => "png",
        "image/webp" => "webp",
        "audio/ogg" => "ogg",
        "audio/mpeg" => "mp3",
        "audio/mp4" => "m4a",
        "video/mp4" => "mp4",
        "application/pdf" => "pdf",
        "text/plain" => "txt",
        _ => "bin",
    };
    let path = dir.join(format!("attachment-{}.{ext}", time::now_millis()));
    tokio::task::spawn_blocking(move || -> Result<PendingMedia> {
        let file = std::fs::File::create_new(&path)?;
        let pending = PendingMedia(path);
        let mut dest = file;
        dest.write_all(&bytes)?;
        dest.flush()?;
        Ok(pending)
    })
    .await?
}
