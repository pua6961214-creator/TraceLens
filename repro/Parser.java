class Parser {
    String clean(String text) {
        return text.strip();
    }
    String heading(String title) {
        return normalize(title);
    }
}
