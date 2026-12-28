//! Every word that the model reads. The terminal and the page say the same.
use crate::page::{Note, Page, first_line};

const RULES: &str = "A wish is a change to make in the file, a question needs an answer. If you disagree with a note, leave the text as it is and say why. \
    Read the place again before you edit it, it may have changed.";

fn cut(text: &str, most: usize) -> String {
    let mut out: String = text.chars().take(most).collect();
    if out.len() < text.len() {
        out.push('…');
    }
    out
}

/// The name of a file as the agent knows it: from the folder where it works.
pub fn name(root: &std::path::Path, path: &std::path::Path) -> String {
    path.strip_prefix(root).unwrap_or(path).to_string_lossy().replace('\\', "/")
}

/// `file:line, section «A → B», at the words «quote», next to your remark «…»`
pub fn place(file: &str, page: &Page, note: &Note) -> String {
    let mut out = file.to_string();
    if note.whole {
        out.push_str(", the document as a whole");
    } else {
        let n = note.block as usize;
        let block = &page.doc.blocks[n];
        let mut line = block.lines.start;
        // In a long block the words say which line it is.
        if matches!(block.kind, crate::doc::Kind::Code(_) | crate::doc::Kind::Front) && note.from > 0 {
            line += block.text[..note.from as usize].matches('\n').count() as u32 + 1;
        }
        out.push_str(&format!(":{line}"));
        let path = page.doc.path(n);
        if !path.is_empty() {
            out.push_str(&format!(", section «{}»", path.join(" → ")));
        }
        let quote = if !note.quote.is_empty() {
            note.quote.trim().replace('\n', " ")
        } else if page.doc.level(n) > 0 {
            String::new()
        } else {
            cut(first_line(&block.text), 160)
        };
        if !quote.is_empty() {
            out.push_str(&format!(", at the words «{quote}»{}", if note.gone { " (they are not in the text any more)" } else { "" }));
        }
    }
    if let Some(said) = note.turns.iter().rev().find(|t| !t.own) {
        out.push_str(&format!(", next to your remark «{}»", cut(&said.text.split_whitespace().collect::<Vec<_>>().join(" "), 200)));
    }
    out
}

pub fn first(place: &str, text: &str) -> String {
    format!(
        "I am reading in my reader and wrote a note in the margin: {place}.\n\n{text}\n\n{RULES} Your last words appear in the margin next to the note while I read on: \
        one to three sentences, in the language of the note. More notes may follow, the same goes for them."
    )
}

pub fn next(place: &str, text: &str) -> String {
    format!("The next note: {place}.\n\n{text}")
}

/// What is left of the notes when the reader closes.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Left {
    /// Documents that the user has read or accepted.
    pub files: Vec<String>,
    /// The place in words of the model and the text of the user.
    pub notes: Vec<(String, String)>,
    /// Document sent back for revision and whether it was offered for approval.
    pub revision: Option<(std::path::PathBuf, bool)>,
}

/// The one message for the model when a document closes. None if there is nothing to say.
pub fn letter(left: &Left, accepted: bool) -> Option<String> {
    let names = left.files.join(", ");
    if left.notes.is_empty() {
        return accepted.then(|| format!("I have read {names} and accept it. Go on and do the work by this document."));
    }
    let start = if left.revision.is_some() {
        format!("Please revise {names} using my feedback below. I have not approved implementation. Read the revised document in full, check it against my notes, then show it in the reader for another review.")
    } else if accepted {
        format!("I have read {names} and accept it with the notes below. They come first:")
    } else {
        format!("I have finished reading {names}. These notes are still open:")
    };
    let notes: Vec<String> = left.notes.iter().enumerate().map(|(i, (place, text))| format!("{}. {place}\n   {}", i + 1, text.replace('\n', "\n   "))).collect();
    let end = if accepted && left.revision.is_none() { " Then go on and do the work by the document." } else { "" };
    Some(format!("{start}\n\n{}\n\n{RULES} At the end say in one line per note what you did with it, in the language of my notes.{end}", notes.join("\n\n")))
}
