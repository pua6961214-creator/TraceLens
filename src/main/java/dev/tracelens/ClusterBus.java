package dev.tracelens;

import redis.clients.jedis.*;
import java.util.concurrent.TimeUnit;

/** Redis carries wakeups only. A timeout always leads to a scan of durable MySQL work. */
final class ClusterBus implements AutoCloseable {
    private static final String KEY="tracelens:ready";
    private final JedisPooled redis;
    private final String node;
    private volatile boolean online;
    private volatile long retryAfter;
    ClusterBus(String node){
        this.node=node;
        var host=new HostAndPort(System.getenv().getOrDefault("TL_REDIS_HOST","redis"),
                Integer.parseInt(System.getenv().getOrDefault("TL_REDIS_PORT","6379")));
        var cfg=DefaultJedisClientConfig.builder().password(System.getenv("TL_REDIS_PASSWORD"))
                .connectionTimeoutMillis(750).socketTimeoutMillis(2500).build();
        redis=new JedisPooled(host,cfg);
        heartbeat();
    }
    void heartbeat(){
        try{
            redis.setex("tracelens:node:"+node,12,"ready");
            online=true;
        }catch(RuntimeException e){degraded();}
    }
    void signal(String id){
        if(!online)return;
        try{
            redis.lpush(KEY,id);
            redis.ltrim(KEY,0,999);
            redis.expire(KEY,60);
        }catch(RuntimeException ex){degraded();}
    }
    void await() throws InterruptedException {
        if(!online||System.nanoTime()<retryAfter){Thread.sleep(750);return;}
        try{redis.brpop(1,KEY);}
        catch(RuntimeException ex){degraded();}
    }
    private void degraded(){online=false;retryAfter=System.nanoTime()+TimeUnit.SECONDS.toNanos(2);}
    String status(){return online?"UP":"DEGRADED";}
    public void close(){redis.close();}
}
