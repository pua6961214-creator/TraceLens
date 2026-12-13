package dev.tracelens;

import com.google.gson.JsonObject;
import java.util.*;
import java.util.regex.Pattern;

public final class RulePlanner implements Agent.Planner {
    static JsonObject read(String tool) {
        JsonObject next = new JsonObject();
        next.addProperty("tool", tool);
        next.add("args", new JsonObject());
        return next;
    }

    static JsonObject finish(String category, String explanation, List<String> refs, String check) {
        var next = read("finish");
        next.add("args", Agent.JSON.toJsonTree(new Agent.Finding(category, explanation, refs, check)));
        return next;
    }

    private static String first(String text, String pattern) {
        var p = Pattern.compile(pattern, Pattern.CASE_INSENSITIVE);
        return text.lines().filter(s -> p.matcher(s).find()).findFirst().orElse("");
    }

    private static String ref(String line) { return line.split(" ", 2)[0]; }

    public JsonObject decide(List<Agent.Step> trace) {
        Map<String, String> views = new HashMap<>();
        for (var action : trace) views.put(action.action(), action.result());
        if (!views.containsKey("read_log")) return read("read_log");
        String log = views.get("read_log");
        String jdk = first(log, "release version .* not supported|invalid target release|UnsupportedClassVersionError");
        if (!jdk.isEmpty()) return finish("jdk", "日志指向 Java 目标版本与运行环境不兼容。",
                List.of(ref(jdk)), "比较 CI 的 java -version、javac -version 和项目 release 配置。");
        String module = first(log, "^L[0-9]+ [|] *ModuleNotFoundError: *No module named ");
        if (!module.isEmpty())return finish("dependency","Python 在当前环境中无法找到导入的模块。",
                List.of(ref(module)), "核对实际运行的解释器、模块搜索路径和依赖声明，再用同一解释器重试导入。");
        String dep = first(log, "Could not resolve dependencies|Could not find artifact|Could not transfer artifact");
        if (!dep.isEmpty()) return finish("dependency", "构建工具无法解析或获取依赖。",
                List.of(ref(dep)), "核查报错中的依赖坐标、版本和制品仓库可用性，再重新解析。");
        String test = first(log, "Tests run: .*Failures: [1-9]|AssertionFailedError|AssertionError");
        if (!test.isEmpty()) {
            if (!views.containsKey("read_tests")) return read("read_tests");
            String assertion = first(views.get("read_tests"), "expected.*(actual|but was)|AssertionError");
            if (!assertion.isEmpty()) return finish("test", "测试断言的实际值与预期值不一致。需核对业务约定与实现。",
                    List.of(ref(test),ref(assertion)), "定位报告中的断言，对照预期与实际，单独重跑该用例。");
            return finish("unknown", "测试阶段失败，缺少足以核实断言的报告。",
                    List.of(ref(test)), "补充失败测试名、预期值与实际值。");
        }
        String error = first(log, "cannot find symbol|incompatible types|';' expected|package .* does not exist");
        if (!error.isEmpty()) {
            if (!views.containsKey("read_diff")) return read("read_diff");
            String diff = views.get("read_diff");
            List<String> evidence = new ArrayList<>(List.of(ref(error)));
            String text = "Java 编译失败。";
            String symbol = first(log, "symbol:.*(method|variable|class) ");
            if (!symbol.isEmpty()) {
                evidence.add(ref(symbol));
                String id = symbol.replaceFirst(".*(?:method|variable|class) +","").split("[^A-Za-z0-9_$]")[0];
                if (!id.isBlank()) {
                    String removed = first(diff, "^D[0-9]+ \\| -[^-].*" + Pattern.quote(id) + "\\b");
                    if (!removed.isEmpty()) {
                        evidence.add(ref(removed));
                        text += "无法解析的符号 "+id+" 出现在删除行中，可能有调用点未同步更新。";
                    } else text += "编译器无法解析符号 "+id+"，变更与故障的关系待核实。";
                }
            } else text += "请按首条具体编译错误核查对应源码。";
            return finish("compile",text,evidence,"比较报错行与变更后的声明、类型和调用点，修正后重新编译。");
        }
        return finish("unknown","仅凭当前日志无法定位具体故障。",
                List.of("L1"),"补充失败阶段、第一条具体异常及完整上下文。");
    }
}
