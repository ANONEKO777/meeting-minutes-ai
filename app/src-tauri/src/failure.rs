use serde::Serialize;

/// A failure a person reads, in the shape the backend sends (`AppError` in `backend/core/errors.py`).
/// `code` never changes, `message` is Traditional Chinese.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Failure {
    pub code: &'static str,
    pub message: String,
}

impl Failure {
    pub fn new(code: &'static str, message: impl Into<String>) -> Failure {
        Failure {
            code,
            message: message.into(),
        }
    }
}
