package dev.tracelens;

import com.google.gson.JsonObject;
import java.util.*;
import java.util.function.*;
import static dev.tracelens.Agent.*;

/** Two isolated first opinions, a merged set of read requests, then one mutual rebuttal.
 * Persist every decision so a new worker resumes at the first missing opinion. */
final class CouncilPlanner implements Planner {
    record Snippet(String id,String title,String body,String source,double score,double lexical,double cosine){}
    record Opinion(String model,String role,int round,String label,String reason,List<String> evidence,
                   String probe,String next,JsonObject usage,String rawReason){}
    private static final List<String> ROLES=List.of("analyst","reviewer");
    private static final Map<String,String> TOOLS=Map.of("read_diff","比对 Git 变更","read_tests","核对测试报告");
    private final Sample sample;
    private final BiConsumer<String,String> save;
    private final Memory memory;
    private final BiFunction<String,Object,JsonObject> request;

    CouncilPlanner(Sample sample,BiConsumer<String,String> save,Memory memory,BiFunction<String,Object,JsonObject> request){
        this.sample=sample;
        this.save=save;
        this.memory=memory;
        this.request=request;
    }
    static List<Snippet> recall(Memory memory,String query){
        if(memory==null)return List.of();
        return memory.forPrompt(query).stream().map(hit->{
            var n=hit.note();
            return new Snippet(n.id(),n.title(),n.body().substring(0,Math.min(n.body().length(),360)),
                    hit.source(),hit.score(),hit.lexical(),hit.cosine());
        }).toList();
    }
    private static void verify(Opinion opinion,String role,int round,List<String> available,Map<String,String> observations){
        if(opinion==null||!role.equals(opinion.role())||round!=opinion.round()||opinion.model()==null||opinion.model().isBlank()
           ||opinion.reason()==null||opinion.reason().isBlank()||opinion.next()==null||opinion.next().isBlank()
           ||!LABELS.contains(opinion.label())||opinion.evidence()==null
           ||opinion.evidence().stream().noneMatch(ref->ref.startsWith("L"))
           ||(!"finish".equals(opinion.probe())&&(round!=1||!available.contains(opinion.probe()))))
            throw new IllegalStateException("发言缺少有效证据，或请求了计划外的工具");
        Set<String> known=new HashSet<>();
        for(String text:observations.values())text.lines().filter(line->line.matches("[LDT][0-9]+ \\| .+"))
                .forEach(line->known.add(line.split(" ",2)[0]));
        if(!known.containsAll(opinion.evidence()))throw new IllegalStateException("只能引用本次实际读取的证据");
    }
    @Override public JsonObject decide(List<Step> steps){
        Map<String,String> observations=new LinkedHashMap<>();
        List<Opinion> opinions=new ArrayList<>();
        List<Snippet> notes=null;
        int strategies=0;
        boolean resolved=false;
        for(var step:steps){
            if(step.action().startsWith("read_"))observations.put(step.action(),step.result());
            switch(step.action()){
                case "strategy" -> strategies++;
                case "recall" -> notes=Arrays.asList(JSON.fromJson(step.result(),Snippet[].class));
                case "opinion" -> opinions.add(JSON.fromJson(step.result(),Opinion.class));
                case "consensus" -> resolved=true;
            }
        }
        if(!observations.containsKey("read_log")){
            if(strategies==0)save.accept("strategy","读取构建日志，检索相关知识，分别形成初判");
            return RulePlanner.read("read_log");
        }
        if(notes==null){
            notes=recall(memory,sample.title()+" "+observations.get("read_log"));
            save.accept("recall",JSON.toJson(notes));
        }
        var available=new ArrayList<String>();
        if(sample.diff()!=null&&!sample.diff().isBlank())available.add("read_diff");
        if(sample.tests()!=null&&!sample.tests().isBlank())available.add("read_tests");
        for(int round=1;round<=2;round++){
            if(round==2){
                // Both initial opinions were generated from the same observations. Execute their
                // proposed probes once, in proposal order, before sharing the common board.
                Set<String> probes=new LinkedHashSet<>();
                for(var o:opinions.subList(0,2))if(!o.probe().equals("finish"))probes.add(o.probe());
                if(strategies<2){
                    String tasks=String.join("、",probes.stream().map(TOOLS::get).toList());
                    save.accept("strategy",probes.isEmpty()?"双方未请求补查，直接交叉复核":"按模型提议"+tasks+"，再交叉复核");
                }
                for(String tool:probes){
                    if(!available.contains(tool))throw new IllegalStateException("材料不在当前任务中");
                    if(!observations.containsKey(tool))return RulePlanner.read(tool);
                }
            }
            for(int index=0;index<2;index++){
                if(opinions.size()>(round-1)*2+index)continue;
                String role=ROLES.get(index);
                var payload=Map.of("role",role,"round",round,"observations",Map.copyOf(observations),
                        "history",round==1?List.of():List.copyOf(opinions.subList(0,2)),
                        "available",round==1?available:List.of(),"knowledge",notes);
                var o=JSON.fromJson(request.apply("/council",payload),Opinion.class);
                verify(o,role,round,available,observations);
                if(index==1&&opinions.getLast().model().equals(o.model()))
                    throw new IllegalStateException("双模型模式需要两个不同的模型");
                if(round==2&&!opinions.get(index).model().equals(o.model()))
                    throw new IllegalStateException("复核前模型已更换，请新建诊断");
                save.accept("opinion",JSON.toJson(o));
                opinions.add(o);
            }
        }
        var a=opinions.get(2);
        var b=opinions.get(3);
        var refs=new LinkedHashSet<>(a.evidence());
        refs.addAll(b.evidence());
        boolean conflict=!a.label().equals(b.label());
        boolean insufficient=a.label().equals("unknown")||
                (a.label().equals("test")&&refs.stream().noneMatch(r->r.startsWith("T")));
        String state=conflict?"conflict":insufficient?"insufficient":"agreed";
        if(!resolved){
            if(strategies<3)save.accept("strategy","汇总复核意见，校验日志行号与失败阶段");
            save.accept("consensus",state);
        }
        if(conflict||insufficient)return RulePlanner.finish("unknown",
                conflict?"复核后两模型仍有分歧，暂不确定故障类型。":"缺少足够的故障证据。",List.copyOf(refs),
                "请对照首条具体异常、代码变更和测试报告复核。");
        String reason=a.rawReason()==null?a.reason():b.rawReason()==null?b.reason():"模型未提供有效解释，请复核引用的原始证据。";
        return RulePlanner.finish(a.label(),reason,List.copyOf(refs),a.next());
    }
}
