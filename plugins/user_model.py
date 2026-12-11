"""user_model: read or correct what she has concluded about the user (app/usermodel.py)."""
from app import toolkit
from app.usermodel import UserModel


@toolkit.tool(
    "user_model",
    "Your working model of the user: how they want to be answered, what they care about, how they "
    "work, what wears their patience. 'view' shows it; 'correct' rewrites it when the user says a "
    "line is wrong or asks you to add one; 'undo' puts the previous version back.",
    {"action": ("string", "view, correct or undo"),
     "text": ("string", "For correct: the whole model as it should now read, under 180 words")},
    required=["action"], approval="safe", keywords=["what do you know about me", "your model of me", "profile of me"],
)
def user_model(args, ctx):
    model, action = UserModel(ctx.data_dir), str(args.get("action") or "").strip().lower()
    if action == "view":
        item = model.get()
        return item["text"] or "You have not worked anything out about the user yet; it builds up as you talk."
    if action == "correct":
        text = str(args.get("text") or "").strip()
        if not text:
            raise ValueError("text is empty")
        return "Your model of the user now reads:\n" + model.set(text, by="owner")["text"]
    if action == "undo":
        return "Put back:\n" + (model.undo()["text"] or "(empty)")
    raise ValueError("action must be view, correct or undo")
