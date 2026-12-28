//! Names of links and footnotes are the same in capitals and in small letters.
use std::hash::{Hash, Hasher};

#[derive(Clone, Copy, Debug)]
pub struct UniCase<S>(S);

fn folded(text: &str) -> impl Iterator<Item = char> {
    text.chars().flat_map(char::to_lowercase).map(|c| if c == 'ς' { 'σ' } else { c })
}
impl<S> UniCase<S> {
    pub fn new(text: S) -> Self {
        UniCase(text)
    }
}

impl<S> std::ops::Deref for UniCase<S> {
    type Target = S;
    fn deref(&self) -> &S {
        &self.0
    }
}

impl<A: AsRef<str>, B: AsRef<str>> PartialEq<UniCase<B>> for UniCase<A> {
    fn eq(&self, other: &UniCase<B>) -> bool {
        folded(self.0.as_ref()).eq(folded(other.0.as_ref()))
    }
}

impl<S: AsRef<str>> Eq for UniCase<S> {}

impl<S: AsRef<str>> Hash for UniCase<S> {
    fn hash<H: Hasher>(&self, state: &mut H) {
        folded(self.0.as_ref()).for_each(|c| c.hash(state));
    }
}

impl<S: AsRef<str>> From<S> for UniCase<S> {
    fn from(text: S) -> Self {
        UniCase(text)
    }
}