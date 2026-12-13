package dev.tracelens;

import java.sql.SQLException;
import java.text.Normalizer;
import java.util.*;
import java.util.regex.Pattern;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import static dev.tracelens.Agent.JSON;

/** Chat history is scoped to its job. Only deliberately saved notes are searchable across jobs. */
final class Memory {
    public record Turn(int number, String question, String answer, List<String> sources, long time) {}
    public record Note(String id, String title, String body, String jobId, boolean builtin, long time) {}

    public record Match(Note note,String source,double score,double lexical,double cosine) {}
    private final VectorIndex vectors;
    private final Store store;
    private static final int WINDOW = 30;

    Memory(Store store) {
        this(store,System.getenv().getOrDefault("TL_EMBED_URL","http://127.0.0.1:18790"));
    }

    Memory(Store store,String endpoint) {
        this.store = store;
        this.vectors=new VectorIndex(store,endpoint);
        String engine = store.shared() ? " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4" : "";
        store.tx(() -> {
            store.write("""
                CREATE TABLE IF NOT EXISTS chat_turns (
                    job_id CHAR(36) NOT NULL, turn_no INT NOT NULL,
                    question_text TEXT NOT NULL, answer_text TEXT NOT NULL,
                    source_json TEXT NOT NULL, created BIGINT NOT NULL,
                    PRIMARY KEY (job_id,turn_no))
                """ + engine);
            store.write("""
                CREATE TABLE IF NOT EXISTS memory_notes (
                    note_id CHAR(36) PRIMARY KEY, title VARCHAR(120) NOT NULL,
                    note_text TEXT NOT NULL, job_id CHAR(36), created BIGINT NOT NULL)
                """ + engine);
            return null;
        });
    }

    private static ResponseStatusException invalid(String reason) {
        return new ResponseStatusException(HttpStatus.BAD_REQUEST, reason);
    }

    private static String checked(String value, int limit, String what) {
        if (value == null || value.isBlank() || value.length() > limit)
            throw invalid(what + "不能为空且最多 " + limit + " 字");
        return value.strip();
    }

    // Serialize the version check and insert across nodes, without locking during model inference.
    private void requireJob(String job, boolean lock) throws SQLException {
        String suffix = lock && store.shared() ? " FOR UPDATE" : "";
        try (var s = store.query("SELECT id FROM jobs WHERE id=?" + suffix, job);
             var r = s.executeQuery()) {
            if (!r.next() || !r.getString(1).equals(job))
                throw new ResponseStatusException(HttpStatus.NOT_FOUND, "任务不存在");
        }
    }

    List<Turn> turns(String job) {
        return store.tx(() -> {
            requireJob(job, false);
            List<Turn> result = new ArrayList<>();
            try (var s = store.query("""
                    SELECT turn_no,question_text,answer_text,source_json,created FROM chat_turns
                    WHERE job_id=? ORDER BY turn_no DESC LIMIT ?
                    """, job, WINDOW);
                 var r = s.executeQuery()) {
                while (r.next())
                    result.add(new Turn(r.getInt(1), r.getString(2), r.getString(3),
                        List.of(JSON.fromJson(r.getString(4), String[].class)), r.getLong(5)));
            }
            Collections.reverse(result);
            return List.copyOf(result);
        });
    }

    Turn append(String job, String question, String answer, List<String> sources, int expectedCount) {
        String q = checked(question, 2000, "问题"), a = checked(answer, 8000, "回答");
        if (expectedCount < 0 || expectedCount == Integer.MAX_VALUE) throw invalid("对话版本无效");
        if (sources == null || sources.size() > 20) throw invalid("来源最多 20 条");
        var refs = sources.stream().map(x -> checked(x, 256, "来源")).distinct().toList();
        return store.tx(() -> {
            requireJob(job, true);
            try (var s = store.query("SELECT MAX(turn_no) FROM chat_turns WHERE job_id=?", job);
                 var r = s.executeQuery()) {
                r.next();
                if (r.getInt(1) != expectedCount)
                    throw new ResponseStatusException(HttpStatus.CONFLICT, "对话已更新，请刷新后重新提问");
            }
            Turn turn = new Turn(expectedCount + 1, q, a, refs, store.now());
            store.write("""
                INSERT INTO chat_turns(job_id,turn_no,question_text,answer_text,source_json,created)
                VALUES(?,?,?,?,?,?)
                """, job, turn.number(), q, a, JSON.toJson(refs), turn.time());
            return turn;
        });
    }

    Note save(String title, String body, String jobId) {
        String name = checked(title, 120, "标题"), content = checked(body, 4000, "知识正文");
        String origin = jobId == null || jobId.isBlank() ? "" : jobId.strip();
        return store.tx(() -> {
            if (!origin.isEmpty()) requireJob(origin, false);
            Note note = new Note(UUID.randomUUID().toString(), name, content, origin, false, store.now());
            store.write("INSERT INTO memory_notes(note_id,title,note_text,job_id,created) VALUES(?,?,?,?,?)",
                        note.id(), name, content, origin, note.time());
            return note;
        });
    }

    void delete(String id) {
        if (BUILTINS.stream().anyMatch(n -> n.id().equals(id)))
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "内置知识卡片只读");
        store.tx(() -> {
            if (store.write("DELETE FROM memory_notes WHERE note_id=?", id) == 0)
                throw new ResponseStatusException(HttpStatus.NOT_FOUND, "知识卡片不存在");
            vectors.delete(id);
            return null;
        });
    }

    private static Note builtin(String id, String title, String body) {
        return new Note("builtin-" + id, title, body, "", true, 0);
    }

    private static final List<Note> BUILTINS = List.of(
        builtin("compile", "Java 编译失败 · 找不到符号",
            "遇到 cannot find symbol，先看 symbol 和 location 指向哪个方法、类或变量，再对照 Git diff 检查改名、签名与导入。若声明已改名，搜索旧调用点，修改后重新编译受影响模块。"),
        builtin("jdk", "JDK 与编译目标版本",
            "出现 invalid target release 或 release version not supported 时，对照 CI 实际使用的 javac -version、构建工具的 JDK 和项目 release。若是 UnsupportedClassVersionError，检查加载字节码的运行时。"),
        builtin("dependency", "Maven 依赖解析失败",
            "Could not find artifact 时先核对仓库、制品坐标和版本。Could not transfer artifact 需再看网络、权限和镜像响应。先验证单个依赖能否解析，再重跑构建。"),
        builtin("test", "测试断言失败",
            "从测试报告中找到首个 AssertionError，对照 expected、actual 及业务约定。固定输入和运行环境，单独重跑失败用例，确认是否依赖其他测试的状态。"),
        builtin("python", "Python 模块导入失败",
            "ModuleNotFoundError 时对照执行测试的 Python 解释器与安装依赖的环境，核对模块名、包名和依赖锁文件。用同一个解释器复现导入，再运行原测试。"),
        builtin("unknown", "退出码与缺失证据",
            "仅有 BUILD FAILURE 或 exit code 1 时先保留待确认状态。请补充失败阶段、首条具体异常、异常前后日志和测试报告，分享前移除密钥。")
    );

    private static final Pattern WORD = Pattern.compile("[a-z0-9_$]+|\\p{IsHan}+");
    private static final Set<String> IGNORE = Set.of(
        "a","an","the","with","to","is","in","for","of","and","at","on","error","failed",
        "构建","日志","失败","问题","检查","如何","什么","这个","需要","错误","建议","查看");
    private static final Map<String, List<String>> ALIASES = Map.of(
        "compile", List.of("编译失败","compiler","javac","找不到符号","cannot find symbol"),
        "jdk", List.of("invalid target release","unsupportedclassversionerror","release version"),
        "dependency", List.of("依赖","dependencies","resolve artifact","find artifact","transfer artifact"),
        "test", List.of("tests","assertionerror","assertionfailederror","断言","测试失败"),
        "python", List.of("modulenotfounderror","no module named","importerror"),
        "unknown", List.of("exit code","退出码","待确认","证据不足"));

    private static String normalize(String text) {
        return Normalizer.normalize(text, Normalizer.Form.NFKC).toLowerCase(Locale.ROOT);
    }

    // English error identifiers remain intact; adjacent Han characters form overlapping bigrams.
    private static Set<String> tokens(String text) {
        var terms = new HashSet<String>();
        var matcher = WORD.matcher(text);
        while (matcher.find()) {
            String word = matcher.group();
            if (Character.UnicodeScript.of(word.codePointAt(0)) == Character.UnicodeScript.HAN) {
                int[] cps = word.codePoints().toArray();
                for (int i = 1; i < cps.length; i++) terms.add(new String(cps, i - 1, 2));
            } else if (word.length() > 1 && !Character.isDigit(word.charAt(0))) {
                terms.add(word);
            }
        }
        ALIASES.forEach((key, synonyms) -> {
            if (synonyms.stream().anyMatch(text::contains)) terms.add(key);
        });
        terms.removeAll(IGNORE);
        return terms;
    }

    private record Hit(Note note, int score) {}

    private static int score(Note n, String phrase, Set<String> terms) {
        if (phrase.isEmpty()) return 1;
        String title = normalize(n.title()), body = normalize(n.body());
        int points = title.contains(phrase) ? 22 : body.contains(phrase) ? 12 : 0;
        var titleTerms = tokens(title);
        var bodyTerms = tokens(body);
        for (String token : terms) {
            if (titleTerms.contains(token)) points += 4;
            else if (bodyTerms.contains(token)) points += 2;
        }
        return points;
    }

    // Avoid leaking irrelevant built-in guidance into a model prompt just because e.g.
    // 'find' occurs in both 'cannot find symbol' and 'could not find artifact'.
    private static final Map<String,Pattern> SIGNALS=Map.of(
        "builtin-compile",Pattern.compile("cannot find symbol|cannot resolve symbol|改名|找不到符号|无法解析的符号"),
        "builtin-jdk",Pattern.compile("invalid target release|release version|unsupportedclassversionerror|jdk|工具链|字节码"),
        "builtin-dependency",Pattern.compile("maven|artifact|dependencies|gradle|依赖|仓库|镜像"),
        "builtin-test",Pattern.compile("assertion|tests run|expected.*(?:actual|but was)|断言|测试失败"),
        "builtin-python",Pattern.compile("modulenotfounderror|no module named|importerror|模块导入"),
        "builtin-unknown",Pattern.compile("exit code|exited with code|退出码|证据不足|缺少证据"));
    List<Note> search(String query,int limit){return ranked(query,limit,false);}
    List<Note> relevant(String query,int limit){return ranked(query,limit,true);}
    private List<Note> ranked(String query, int limit,boolean prompt) {
        if (limit < 1 || limit > 100) throw invalid("检索数量必须在 1 到 100 之间");
        String phrase = normalize(query == null ? "" : query.strip());
        Set<String> terms = tokens(phrase);
        return notes().stream().filter(n->!prompt||!n.builtin()||SIGNALS.get(n.id()).matcher(phrase).find())
            .map(n -> new Hit(n, score(n, phrase, terms)))
            .filter(hit -> hit.score() > 0 && (!prompt || hit.note().builtin() || hit.score()>=4))
            .sorted(Comparator.comparingInt(Hit::score).reversed()
                .thenComparing(hit -> hit.note().builtin())
                .thenComparing(Comparator.comparingLong((Hit h) -> h.note().time()).reversed())
                .thenComparing(hit -> hit.note().id()))
            .limit(limit).map(Hit::note).toList();
    }
    // Read a consistent snapshot and release the Store before scoring the local notebook.
    private List<Note> notes(){
        return store.tx(() -> {
            var result = new ArrayList<>(BUILTINS);
            try (var s = store.query("SELECT note_id,title,note_text,job_id,created FROM memory_notes");
                 var r = s.executeQuery()) {
                while (r.next()) result.add(new Note(r.getString(1), r.getString(2), r.getString(3),
                                                   r.getString(4), false, r.getLong(5)));
            }
            return result;
        });
    }

    boolean vectorReady(){return vectors.ready();}

    /** Two independent candidate lists, then an interpretable local reranker.
     * Scores are for ordering, not calibrated probabilities. */
    List<Match> forPrompt(String query){
        // Searching the library can tolerate adjacent topics. Grounding an inference
        // should favor a specific error signature and exclude competing canned advice.
        String phrase=normalize(query);
        boolean identified=SIGNALS.values().stream().anyMatch(pattern->pattern.matcher(phrase).find());
        return retrieve(query,12).stream().filter(hit->{
            if(!hit.note().builtin())return true;
            boolean direct=SIGNALS.get(hit.note().id()).matcher(phrase).find();
            return direct||(!identified&&hit.cosine()>=0.60);
        }).limit(3).toList();
    }
    List<Match> retrieve(String query,int limit){
        if(limit<1||limit>100)throw invalid("检索数量必须在 1 到 100 之间");
        if(query==null||query.isBlank())return List.of();
        var phrase=normalize(query.strip());
        var terms=tokens(phrase);
        var hits=notes().stream().map(n->new Hit(n,score(n,phrase,terms)))
            .sorted(Comparator.comparingInt(Hit::score).reversed()
              .thenComparing(Comparator.comparingLong((Hit h)->h.note().time()).reversed())
              .thenComparing(h->h.note().id())).toList();
        var cosines=vectors.similarities(query,hits.stream().map(Hit::note).toList());
        int depth=Math.max(12,limit*3);
        var candidates=new LinkedHashSet<Hit>();
        hits.stream().filter(h->h.score()>0).limit(depth).forEach(candidates::add);
        hits.stream().filter(h->cosines.getOrDefault(h.note().id(),0d)>=0.49)
            .sorted(Comparator.comparingDouble((Hit h)->cosines.get(h.note().id())).reversed())
            .limit(depth).forEach(candidates::add);
        var matches=new ArrayList<Match>();
        for(var h:candidates){
            var n=h.note();
            boolean exactSignal=n.builtin()&&SIGNALS.get(n.id()).matcher(phrase).find();
            boolean lexicalHit=h.score()>0&&(n.builtin()?exactSignal:h.score()>=4);
            Double raw=cosines.get(n.id());
            double cosine=raw==null?0d:raw;
            if(!lexicalHit&&cosine<0.49)continue;
            double lex=h.score()/(h.score()+8.0);
            double dense=Math.clamp((cosine-0.28)/0.48,0.0,1.0);
            double base=raw==null?lex:0.5*lex+0.5*dense;
            // Prioritize literal error signatures and exact title hits over related symptoms.
            double rerank=base+(exactSignal?0.10:0.0)+(normalize(n.title()).contains(phrase)?0.10:0.0);
            matches.add(new Match(n,raw==null?"lexical":"hybrid",rounded(rerank/1.20),rounded(lex),rounded(cosine)));
        }
        return matches.stream().sorted(Comparator.comparingDouble(Match::score).reversed()
                .thenComparing(m->m.note().builtin())
                .thenComparing(Comparator.comparingLong((Match m)->m.note().time()).reversed())
                .thenComparing(m->m.note().id())).limit(limit).toList();
    }
    private static double rounded(double value){return Math.round(value*10000)/10000d;}
}
