package dev.tracelens;

import com.google.gson.JsonObject;
import java.util.*;
import java.util.function.*;
import static dev.tracelens.Agent.*;

/** The planner is reconstructed from the last committed journal on every tool transition.
 * No private model reasoning is saved: the board records only claims and evidence. */
final class PilotPlanner implements Planner {
    static final int MAX=4;
    private static final Map<String,String> NAMES=Map.of("compile","编译失败","dependency","依赖问题",
            "jdk","工具链不兼容","test","测试断言失败","unknown","待确认");
    private static final Map<String,String> PROBE=Map.of("read_diff","查看 Git 变更","read_tests","读取测试报告");
    record Vote(String role,int round,String model,boolean fallback,String label,String reason,
                List<String> evidence,String probe,String next,JsonObject usage,String rawReason){}
    record Board(int round,List<String> agreed,List<String> issues,String draft,String stop,
                 List<String> actions,String signature,String state,List<String> seen){}
    final Sample sample;
    final BiConsumer<String,String> save;
    final Memory memory;
    final BiFunction<String,Object,JsonObject> post;
    PilotPlanner(Sample s,BiConsumer<String,String> save,Memory memory,BiFunction<String,Object,JsonObject> post){
        this.sample=s;this.save=save;this.memory=memory;this.post=post;
    }
    static String brief(Board b,Vote a,Vote r,List<String> delta){
        return "新增材料 "+delta+"；待核实 "+b.issues()+"；相同证据 "+b.agreed()+
                "\n分析 "+a.label()+a.evidence()+" "+clip(a.reason(),84)+
                "\n审查 "+r.label()+r.evidence()+" "+clip(r.reason(),84);
    }
    static String clip(String s,int max){return s.substring(0,Math.min(s.length(),max));}
    static Board merge(Vote a,Vote b,List<String> available,Set<String> seen,Board prev){
        var shared=new ArrayList<String>();
        var issues=new ArrayList<String>();
        boolean same=a.label().equals(b.label());
        boolean independent=!a.model().equals(b.model());
        boolean supported=!a.label().equals("test")||
                java.util.stream.Stream.concat(a.evidence().stream(),b.evidence().stream()).anyMatch(k->k.startsWith("T"));
        boolean agree=independent&&same&&supported&&!a.label().equals("unknown");
        if(!independent)issues.add("只收到单一模型的结果，无法独立交叉验证");
        if(!same)issues.add("分歧 · "+NAMES.get(a.label())+" / "+NAMES.get(b.label()));
        else if(agree)shared.add("两方判断为"+NAMES.get(a.label()));
        else issues.add(supported?"仍需更具体的失败证据":"缺少可用的测试报告行");
        a.evidence().stream().filter(b.evidence()::contains).forEach(k->shared.add("共同引用 "+k));
        var actions=new LinkedHashSet<String>();
        for(var vote:List.of(a,b))if(available.contains(vote.probe()))actions.add(vote.probe());
        if(!agree&&actions.isEmpty()&&!available.isEmpty()){
            String need=List.of(a.label(),b.label()).contains("test")?"read_tests":"read_diff";
            actions.add(available.contains(need)?need:available.getFirst());
        }
        if(a.round()>=MAX)actions.clear();
        for(String action:actions)issues.add("待补查 · "+PROBE.get(action));
        String signature=a.label()+"|"+b.label()+"|"+new TreeSet<>(a.evidence())+"|"+new TreeSet<>(b.evidence())+"|"+new TreeSet<>(seen);
        String stop="";
        if(actions.isEmpty()&&prev!=null){
            if(agree)stop="分类一致，已完成交叉复核";
            else if(signature.equals(prev.signature()))stop="两轮判断及证据均无变化，停止重复推理";
            else if(a.round()>=MAX)stop="达到四轮上限，保留分歧供复核";
        }
        String draft=NAMES.get(a.label())+" · "+clip(a.reason(),120);
        return new Board(a.round(),shared,issues,draft,stop,List.copyOf(actions),signature,
                agree?"agreed":same?"insufficient":"conflict",List.copyOf(seen));
    }
    static void validateVote(Vote v,int round,String role,List<String> choices,Map<String,String> obs){
        if(v==null||!role.equals(v.role())||v.round()!=round||v.model()==null||v.model().isBlank()||
            !LABELS.contains(v.label())||v.reason()==null||v.reason().isBlank()||v.next()==null||v.next().isBlank()||
            (!"finish".equals(v.probe())&&!choices.contains(v.probe()))||v.evidence()==null||v.evidence().size()>4||
             v.evidence().stream().noneMatch(x->x.startsWith("L")))
            throw new IllegalStateException("模型计划或证据格式无效");
        var valid=new HashSet<String>();
        for(var text:obs.values())text.lines().filter(x->x.matches("[LDT][0-9]+ \\| .+"))
                .forEach(x->valid.add(x.split(" ",2)[0]));
        if(!valid.containsAll(v.evidence()))throw new IllegalStateException("发言引用了尚未读取的证据");
    }

    public JsonObject decide(List<Step> history){
        var obs=new LinkedHashMap<String,String>();
        var votes=new ArrayList<Vote>();
        List<CouncilPlanner.Snippet> notes=null;
        Board board=null;
        boolean planned=false,resolved=false;
        int strategies=0,contexts=0;
        for(var step:history){
            if(step.action().startsWith("read_"))obs.put(step.action(),step.result());
            switch(step.action()){
                case "recall" -> notes=List.of(JSON.fromJson(step.result(),CouncilPlanner.Snippet[].class));
                case "strategy" -> {planned=true;strategies++;}
                case "context" -> contexts++;
                case "opinion" -> votes.add(JSON.fromJson(step.result(),Vote.class));
                case "blackboard" -> board=JSON.fromJson(step.result(),Board.class);
                case "consensus" -> resolved=true;
            }
        }
        if(!planned){save.accept("strategy","读取日志，检索排障知识，分别提出首轮判断");strategies++;}
        if(!obs.containsKey("read_log"))return RulePlanner.read("read_log");
        if(notes==null){
            notes=CouncilPlanner.recall(memory,sample.title()+" "+obs.get("read_log"));
            save.accept("recall",JSON.toJson(notes));
        }
        var choices=new ArrayList<String>();
        if(!obs.containsKey("read_diff")&&sample.diff()!=null&&!sample.diff().isBlank())choices.add("read_diff");
        if(!obs.containsKey("read_tests")&&sample.tests()!=null&&!sample.tests().isBlank())choices.add("read_tests");
        while(true){
            if(board!=null){
                if(strategies<=board.round()){
                    String next=board.actions().isEmpty()?"交换意见并核对分歧":String.join("、",board.actions().stream().map(PROBE::get).toList());
                    save.accept("strategy","第 "+board.round()+" 轮后 · "+(board.stop().isEmpty()?next:board.stop()));strategies++;
                }
                if(!board.stop().isEmpty()){
                    if(!resolved)save.accept("consensus",board.state());
                    Vote a=votes.get(votes.size()-2),b=votes.getLast();
                    var refs=new LinkedHashSet<>(a.evidence());refs.addAll(b.evidence());
                    if(!board.state().equals("agreed"))return RulePlanner.finish("unknown",
                            "模型未形成有充分证据的共识。"+board.stop()+"。",List.copyOf(refs),"核对首个异常与代码变更，补充相关日志后再试。");
                    return RulePlanner.finish(a.label(),a.rawReason()==null?a.reason():b.reason(),List.copyOf(refs),a.next());
                }
                for(String tool:board.actions()){
                    if(obs.containsKey(tool))continue;
                    if(!choices.contains(tool))throw new IllegalStateException("未提供计划中的材料");
                    return RulePlanner.read(tool);
                }
            }
            int round=board==null?1:board.round()+1;
            if(round>MAX)throw new IllegalStateException("超过推理预算");
            int cursor=2*(round-1);
            var delta=new ArrayList<>(obs.keySet());
            if(board!=null)delta.removeAll(board.seen());
            String context=board==null?"":brief(board,votes.get(cursor-2),votes.get(cursor-1),delta);
            if(contexts<round){
                save.accept("context",board==null?"首轮 · 双方各自读取相同证据，不注入对方发言":
                        "第 "+round+" 轮 · 将 "+cursor+" 条历史意见压缩为 "+context.length()+" 字摘要，新增材料 "+delta.size()+" 项，保留原始证据编号");
                contexts++;
            }
            while(votes.size()<cursor+2){
                String role=votes.size()==cursor?"analyst":"reviewer";
                var pins=new LinkedHashSet<String>();
                if(cursor>0)for(var old:votes.subList(cursor-2,cursor))pins.addAll(old.evidence());
                var payload=Map.of("role",role,"round",round,"observations",obs,"brief",context,
                        "delta",List.copyOf(delta),"pins",List.copyOf(pins),
                        "available",round<MAX?choices:List.of(),"knowledge",notes);
                Vote v=JSON.fromJson(post.apply("/pilot",payload),Vote.class);
                validateVote(v,round,role,round<MAX?choices:List.of(),obs);
                save.accept("opinion",JSON.toJson(v));
                votes.add(v);
                save.accept("route","第 "+round+" 轮 · "+(role.equals("analyst")?"分析":"审查")+" · "+v.model()+(v.fallback()?" · 备用路由":""));
            }
            board=merge(votes.get(cursor),votes.get(cursor+1),choices,obs.keySet(),board);
            save.accept("blackboard",JSON.toJson(board));
        }
    }
}
