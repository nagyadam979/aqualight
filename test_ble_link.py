#!/usr/bin/env python3
"""Production BLE protocol + adapter, deterministic NimBLE/FreeRTOS doubles.

No radio, PINs, network or device access. Compile both with ASan/UBSan.
"""
from pathlib import Path
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
COMMON = r'''
#include "ble_protocol.h"
#include <cassert>
#include <cstring>
#include <string>
#include <vector>
using namespace blelink;
Frame request(uint16_t id,const std::string& body,size_t offset=0,size_t amount=170) {
 Frame f;size_t n=std::min(amount,body.size()-offset);f.length=HEADER_SIZE+n;
 f.data[0]=1;f.data[1]=1;write16(f.data+2,id);write16(f.data+4,offset);
 write16(f.data+6,body.size());write16(f.data+8,n);std::memcpy(f.data+10,body.data()+offset,n);return f;
}
'''
PROTOCOL = COMMON + r'''
#include <cstdio>
int main(){
 Protocol p;p.reset(1);Frame out;char text[REQUEST_LIMIT+1];size_t length;uint16_t id;
 std::string large(REQUEST_LIMIT,'x');
 auto first=request(1,large);assert(p.receive(first.data,first.length,0));
 auto reorder=request(1,large,340);assert(!p.receive(reorder.data,reorder.length,1));
 assert(!p.receiveRequest(text,sizeof(text),&length,&id));
 assert(!p.receive(first.data,first.length,2)); // Duplicate offset never appends.
 for(size_t off=170;off<large.size();off+=170){auto f=request(1,large,off);assert(p.receive(f.data,f.length,3));}
 assert(!p.receiveRequest(text,large.size(),&length,&id)); // Terminator needs one byte.
 assert(p.receiveRequest(text,sizeof(text),&length,&id)&&id==1&&length==large.size()&&text[length]==0);
 assert(std::string(text,length)==large&&!p.receiveRequest(text,sizeof(text),&length,&id));
 assert(!p.reply(2,"{}",2,4)&&!p.reply(1,"",0,4));
 std::string response(RESPONSE_LIMIT,'y');assert(!p.reply(1,response.data(),response.size()+1,4));
 assert(p.reply(1,response.data(),response.size(),4));response.assign(response.size(),'z'); // Copy lifetime.
 assert(!p.receive(request(2,"{}").data,12,5)); // No request backlog during response.
 std::string reconstructed;uint32_t now=5;
 while(p.prepare(out,20,now)){
  assert(out.length<=20&&out.data[1]==2&&read16(out.data+2)==1&&read16(out.data+4)==reconstructed.size());
  assert(read16(out.data+6)==RESPONSE_LIMIT);
  if(reconstructed.empty()) {p.sent(false,now);assert(!p.prepare(out,20,now+19));now+=20;assert(p.prepare(out,20,now));}
  reconstructed.append(reinterpret_cast<const char*>(out.data+10),out.length-10);p.sent(true,now);now+=5;
 }
 assert(reconstructed==std::string(RESPONSE_LIMIT,'y')&&p.counters().txRejected==1);
 assert(!p.receive(first.data,first.length,now)); // Completed ID cannot execute again.
 auto second=request(2,"{}");assert(p.receive(second.data,second.length,now));
 assert(p.receiveRequest(text,sizeof(text),&length,&id)&&id==2);
 p.tick(now+APPLICATION_MS);assert(!p.reply(2,"{}",2,now+APPLICATION_MS));
 assert(p.counters().applicationTimeouts==1&&!p.receive(second.data,second.length,now+APPLICATION_MS));

 Protocol timeout;timeout.reset(2);assert(timeout.receive(first.data,first.length,UINT32_MAX-2000));
 auto next=request(1,large,170);assert(timeout.receive(next.data,next.length,UINT32_MAX-1));
 timeout.tick(12998);assert(timeout.counters().assemblyTimeouts==0);
 timeout.tick(12999);assert(timeout.counters().assemblyTimeouts==1);
 assert(!timeout.receive(first.data,first.length,13000)); // Same ID reserved even on expiry.
 auto fresh=request(2,"{}");assert(timeout.receive(fresh.data,fresh.length,13000));
 assert(timeout.receiveRequest(text,sizeof(text),&length,&id));
 timeout.reset(3);assert(timeout.receive(fresh.data,fresh.length,UINT32_MAX-10));
 assert(timeout.receiveRequest(text,sizeof(text),&length,&id));assert(timeout.reply(id,"{}",2,UINT32_MAX-10));
 timeout.tick(29988);assert(timeout.counters().responseTimeouts==0);
 timeout.tick(29989);assert(timeout.counters().responseTimeouts==1&&!timeout.prepare(out,180,29989));
 timeout.reset(3);assert(timeout.receive(first.data,first.length,0)); // New connection restarts IDs.
 timeout.reset(4);assert(!timeout.receiveRequest(text,sizeof(text),&length,&id)&&!timeout.reply(1,"{}",2,0));
 auto last=request(65535,"{}");assert(timeout.receive(last.data,last.length,0));
 assert(timeout.receiveRequest(text,sizeof(text),&length,&id)&&id==65535);
 assert(timeout.reply(id,"{}",2,0)&&timeout.prepare(out,180,0));timeout.sent(true,0);
 auto wrappedId=request(1,"{}");assert(!timeout.receive(wrappedId.data,wrappedId.length,1));
 timeout.reset(5);assert(timeout.receive(wrappedId.data,wrappedId.length,2));

 Protocol invalid;invalid.reset(1);
 for(size_t n=0;n<HEADER_SIZE;++n)assert(!invalid.receive(first.data,n,0));
 for(unsigned field: {0u,1u,2u,8u}){auto bad=first;bad.data[field]=0;assert(!invalid.receive(bad.data,bad.length,0));}
 auto bad=first;write16(bad.data+6,REQUEST_LIMIT+1);assert(!invalid.receive(bad.data,bad.length,0));
 bad=first;write16(bad.data+4,65535);assert(!invalid.receive(bad.data,bad.length,0));
 bad=first;write16(bad.data+8,65535);assert(!invalid.receive(bad.data,bad.length,0));
 bad=first;bad.data[HEADER_SIZE]=0;assert(!invalid.receive(bad.data,bad.length,0));
 assert(!invalid.receive(first.data,first.length-1,0));
 uint32_t random=123;uint8_t fuzz[FRAME_LIMIT+1];
 for(unsigned run=0;run<5000;++run){random=random*1664525+1013904223;size_t n=random%sizeof(fuzz);
  for(size_t i=0;i<n;++i){random=random*1664525+1013904223;fuzz[i]=random>>24;}invalid.receive(fuzz,n,run);}
 static_assert(sizeof(Protocol)<9000,"BLE protocol storage grew");
 std::printf("PASS BLE protocol: %zu B fixed storage, contiguous bounded frames, rejection/fuzz, no replay, lifecycle/deadlines/wrap, backpressure copy lifetime\n",sizeof(Protocol));
}
'''
HMAC = r'''
#include "hmac_sha256.h"
#include <cassert>
#include <cstdio>
#include <string>
static std::string hexOf(const uint8_t*p,size_t n){static const char*d="0123456789abcdef";std::string s;
 for(size_t i=0;i<n;++i){s+=d[p[i]>>4];s+=d[p[i]&15];}return s;}
static std::string mac(const std::string&key,const std::string&msg,size_t split){
 uint8_t out[32];aqua::HmacSha256 h(reinterpret_cast<const uint8_t*>(key.data()),key.size());
 h.update(msg.data(),split);h.update(msg.data()+split,msg.size()-split);h.finish(out);return hexOf(out,32);}
int main(){
 // RFC 4231 cases 2 and 6, split updates, and a multi-block SHA-256.
 const std::string jefe="what do ya want for nothing?";
 for(size_t split:{size_t(0),size_t(5),jefe.size()})
  assert(mac("Jefe",jefe,split)=="5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843");
 assert(mac(std::string(131,'\xaa'),"Test Using Larger Than Block-Size Key - Hash Key First",17)==
  "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54");
 aqua::Sha256 sha;std::string a(1000,'a');sha.update(a.data(),999);sha.update(a.data(),1);uint8_t d[32];sha.finish(d);
 assert(hexOf(d,32)=="41edece42d63e8d9bf515a9ba6932e1c20cbc9f5a5d134645adb5db1b9737ea3");
 uint8_t bytes[2]={0xab,0x01};assert(aqua::hexEquals("ab01",bytes,2)&&!aqua::hexEquals("ab02",bytes,2)&&!aqua::hexEquals("AB01",bytes,2));
 std::puts("PASS HMAC-SHA256: RFC 4231 vectors, long key, split updates, multi-block digest, lowercase constant-time compare");
}
'''
NIMBLE = r'''
#pragma once
#include <cstdint>
#include <cstddef>
#include <string>
#include <vector>
#include <cassert>
constexpr int BLE_HS_IO_DISPLAY_ONLY=1;
constexpr uint8_t BLE_HS_ADV_F_DISC_GEN=0x02;
struct BleHsConfig {unsigned sm_sc_only:1;};inline BleHsConfig ble_hs_cfg{};
namespace NIMBLE_PROPERTY {enum {READ=1,READ_ENC=2,READ_AUTHEN=4,WRITE=8,WRITE_ENC=16,WRITE_AUTHEN=32,NOTIFY=64};}
struct NimBLEConnInfo {
 uint16_t handle=7,mtu=23;bool encrypted=true,authenticated=true;uint8_t keySize=16;
 uint16_t getConnHandle()const{return handle;}uint16_t getMTU()const{return mtu;}
 bool isEncrypted()const{return encrypted;}bool isAuthenticated()const{return authenticated;}
 uint8_t getSecKeySize()const{return keySize;}
};
class NimBLECharacteristic;class NimBLEServer;class NimBLEService;
class NimBLECharacteristicCallbacks {public:virtual ~NimBLECharacteristicCallbacks()=default;
 virtual void onRead(NimBLECharacteristic*,NimBLEConnInfo&){}
 virtual void onSubscribe(NimBLECharacteristic*,NimBLEConnInfo&,uint16_t){}
};
class NimBLEServerCallbacks {public:virtual ~NimBLEServerCallbacks()=default;
 virtual void onConnect(NimBLEServer*,NimBLEConnInfo&){}virtual void onDisconnect(NimBLEServer*,NimBLEConnInfo&,int){}
 virtual void onMTUChange(uint16_t,NimBLEConnInfo&){}virtual void onAuthenticationComplete(NimBLEConnInfo&){}
};
inline bool notifyOkay=true;inline unsigned notifyCalls=0;
inline std::vector<std::vector<uint8_t>> notifications;
class NimBLECharacteristic {
public:std::string uuid,value;uint16_t properties,maxLen;NimBLECharacteristicCallbacks* callbacks=nullptr;
 NimBLECharacteristic(const char*u,uint16_t p,uint16_t max,NimBLEService* =nullptr):uuid(u),properties(p),maxLen(max){}
 virtual ~NimBLECharacteristic()=default;
 void setValue(const char*s){value=s;}void setValue(const uint8_t*p,size_t n){assert(n<=maxLen);value.assign(reinterpret_cast<const char*>(p),n);}
 void setCallbacks(NimBLECharacteristicCallbacks*c){callbacks=c;}
 bool notify(const uint8_t*p,size_t n,uint16_t handle){assert(handle!=0xffff);++notifyCalls;
  if(!notifyOkay)return false;notifications.emplace_back(p,p+n);return true;}
 void write(const uint8_t*p,uint16_t n,NimBLEConnInfo&i){writeEvent(p,n,i);}
protected:virtual void writeEvent(const uint8_t*,uint16_t,NimBLEConnInfo&){}
};
class NimBLEService {public:std::vector<NimBLECharacteristic*> chars;
 ~NimBLEService(){for(auto*c:chars)delete c;}
 void addCharacteristic(NimBLECharacteristic*c){chars.push_back(c);}
 NimBLECharacteristic*createCharacteristic(const char*u,uint32_t p,uint16_t max){auto*c=new NimBLECharacteristic(u,p,max);addCharacteristic(c);return c;}
};
class NimBLEAdvertisementData {public:uint8_t flags=0;std::string service,name,manufacturer;size_t used=0;
 bool fits(size_t n){if(used+2+n>31)return false;used+=2+n;return true;}
 bool setFlags(uint8_t f){flags=f;return true;}bool addServiceUUID(const char*u){service=u;return true;}
 bool setName(const std::string&n){if(!fits(n.size()))return false;name=n;return true;}
 bool setManufacturerData(const uint8_t*p,size_t n){if(!fits(n))return false;manufacturer.assign(reinterpret_cast<const char*>(p),n);return true;}
};
class NimBLEServer {public:NimBLEServerCallbacks* callbacks=nullptr;NimBLEService*service=nullptr;unsigned disconnections=0;uint8_t connectedCount=0;NimBLEConnInfo peerInfo;bool disconnectOkay=true,advertiseOnDisconnectValue=false;
 ~NimBLEServer(){delete service;}
 void setCallbacks(NimBLEServerCallbacks*c,bool own){assert(!own);callbacks=c;}
 void advertiseOnDisconnect(bool b){advertiseOnDisconnectValue=b;}
 NimBLEService*createService(const char*){service=new NimBLEService;return service;}
 uint8_t getConnectedCount()const{return connectedCount;}
 bool start(){return true;}bool disconnect(uint16_t){++disconnections;return disconnectOkay;}
 NimBLEConnInfo getPeerInfoByHandle(uint16_t)const{return peerInfo;}
};
class NimBLEAdvertising {public:bool started=false,startOkay=true;unsigned startCalls=0,stopCalls=0;
 unsigned advertisementCalls=0,scanResponseCalls=0;bool advertisementOkay=true,scanResponseOkay=true;
 NimBLEAdvertisementData advertisement,scanResponse;void(*afterScanResponse)()=nullptr;void(*afterStop)()=nullptr;
 bool isAdvertising()const{return started;}
 uint16_t minInterval=0,maxInterval=0;void setMinInterval(uint16_t v){minInterval=v;}void setMaxInterval(uint16_t v){maxInterval=v;}
 void enableScanResponse(bool b){assert(b);}bool addServiceUUID(const char*){return true;}
 bool setName(const char*){return true;}
 bool setAdvertisementData(const NimBLEAdvertisementData&d){++advertisementCalls;if(!advertisementOkay)return false;advertisement=d;return true;}
 bool setScanResponseData(const NimBLEAdvertisementData&d){++scanResponseCalls;if(!scanResponseOkay)return false;scanResponse=d;if(afterScanResponse)afterScanResponse();return true;}
 bool start(){++startCalls;if(!startOkay)return false;started=true;return true;}
 bool stop(){++stopCalls;started=false;if(afterStop)afterStop();return true;}
};
class NimBLEDevice {public:
 inline static NimBLEServer* server=nullptr;inline static NimBLEAdvertising adv;
 inline static bool failInit=false,failDeinit=false,bonding=false,mitm=false,sc=false;inline static uint32_t passkey=0;
 inline static unsigned deinitCalls=0;
 static bool init(const std::string&){return !failInit;}
 static bool deinit(bool clearAll){++deinitCalls;assert(clearAll);if(failDeinit)return false;
  delete server;server=nullptr;adv.started=false;adv.advertisement={};adv.scanResponse={};return true;}
 static void setSecurityAuth(bool b,bool m,bool s){bonding=b;mitm=m;sc=s;}
 static void setSecurityPasskey(uint32_t p){passkey=p;}static void setSecurityIOCap(int i){assert(i==BLE_HS_IO_DISPLAY_ONLY);}
 static bool setMTU(uint16_t mtu){assert(mtu==183);return true;}
 static NimBLEServer*createServer(){server=new NimBLEServer;return server;}
 static NimBLEAdvertising*getAdvertising(){return &adv;}
};
'''
FREERTOS = r'''
#pragma once
#include <cstdint>
#include <cstddef>
using UBaseType_t=unsigned;using BaseType_t=int;using TickType_t=uint32_t;
constexpr int pdTRUE=1,pdFALSE=0;
'''
QUEUE = r'''
#pragma once
#include "FreeRTOS.h"
using QueueHandle_t=void*;
QueueHandle_t xQueueCreate(UBaseType_t,size_t);
void vQueueDelete(QueueHandle_t);
BaseType_t xQueueSend(QueueHandle_t,const void*,TickType_t);
BaseType_t xQueueReceive(QueueHandle_t,void*,TickType_t);
'''
RANDOM = r'''
#pragma once
#include <cstddef>
#include <cstdint>
inline uint8_t nextRandom=0x10;
inline void esp_fill_random(void*p,size_t n){auto*b=static_cast<uint8_t*>(p);for(size_t i=0;i<n;++i)b[i]=nextRandom++;}
'''
ADAPTER = COMMON + r'''
#include "ble_link.h"
#include "NimBLEDevice.h"
#include "freertos/queue.h"
#include "esp_random.h"
#include <deque>
#include <cstdio>
uint32_t now=0;uint32_t millis(){return now;}
struct Queue {unsigned cap;size_t size;std::deque<std::vector<uint8_t>> items;};
Queue*queue=nullptr;
QueueHandle_t xQueueCreate(UBaseType_t n,size_t size){assert(!queue);queue=new Queue{n,size,{}};return queue;}
void vQueueDelete(QueueHandle_t p){assert(p==queue);delete queue;queue=nullptr;}
BaseType_t xQueueSend(QueueHandle_t p,const void*data,TickType_t wait){assert(p==queue&&wait==0);
 if(queue->items.size()==queue->cap)return pdFALSE;const auto*bytes=static_cast<const uint8_t*>(data);
 queue->items.emplace_back(bytes,bytes+queue->size);return pdTRUE;}
BaseType_t xQueueReceive(QueueHandle_t p,void*data,TickType_t wait){assert(p==queue&&wait==0);
 if(queue->items.empty())return pdFALSE;std::memcpy(data,queue->items.front().data(),queue->size);queue->items.pop_front();return pdTRUE;}
void poll(uint32_t at){now=at;unsigned before=notifyCalls;tick(now);assert(notifyCalls<=before+1);}
bool authenticated=false;
bool receiveRequest(char*t,size_t cap,size_t*n,uint16_t*id){return blelink::receiveRequest(t,cap,n,id,&authenticated);}
int main(){
 static const uint8_t key[KEY_SIZE]={0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15};static const uint8_t zero[KEY_SIZE]={};
 assert(!suspend()&&!resume());
 Config c;c.channels=2;c.name="Aqua-Test";c.commandKey=key;c.version="1.4.0-ble";
 Config bad=c;bad.commandKey=nullptr;assert(!begin(bad));bad=c;bad.commandKey=zero;assert(!begin(bad));
 bad=c;bad.version="bad\"json";assert(!begin(bad));
 bad=c;bad.name="12345678901234";assert(!begin(bad)); // Name + status packet must fit the scan response.
 static const uint8_t early[blebroadcast::MANUFACTURER_SIZE]={};assert(!setBroadcast(early,sizeof(early))); // Not started yet.
 NimBLEDevice::failInit=true;assert(!begin(c)&&!ready()&&!queue);NimBLEDevice::failInit=false;
 assert(begin(c)&&ready()&&!connected()&&queue->cap==4);
 assert(!NimBLEDevice::bonding&&!NimBLEDevice::mitm&&!NimBLEDevice::sc&&!ble_hs_cfg.sm_sc_only&&NimBLEDevice::passkey==0); // No OS pairing requested.
 assert(NimBLEDevice::adv.started);
 assert(NimBLEDevice::adv.minInterval==400&&NimBLEDevice::adv.maxInterval==480); // 250-300 ms, not the 30-60 ms default.
 auto*s=NimBLEDevice::server;auto*rx=s->service->chars[0];auto*tx=s->service->chars[1];auto*info=s->service->chars[2];
 assert(rx->properties==NIMBLE_PROPERTY::WRITE);
 assert(tx->properties==(NIMBLE_PROPERTY::READ|NIMBLE_PROPERTY::NOTIFY)&&tx->value.empty());
 assert(info->properties==NIMBLE_PROPERTY::READ);
 // An unencrypted, unpaired phone is a normal client in protocol 2.
 NimBLEConnInfo peer;peer.encrypted=false;peer.authenticated=false;peer.keySize=0;s->peerInfo=peer;
 nextRandom=0x10;s->callbacks->onConnect(s,peer);poll(0);
 assert(connected()&&!suspend());auto one=request(1,"{}");
 tx->callbacks->onSubscribe(tx,peer,1);info->callbacks->onRead(info,peer);
 assert(info->value.find("\"maxFrame\":20")!=std::string::npos&&info->value.find("1.4.0-ble")!=std::string::npos);
 assert(info->value.find("\"protocol\":2,\"auth\":\"hmac-sha256\",\"nonce\":\"101112131415161718191a1b1c1d1e1f\"")!=std::string::npos);
 rx->write(one.data,one.length,peer);poll(1);char text[REQUEST_LIMIT+1];size_t n;uint16_t id;
 assert(receiveRequest(text,sizeof(text),&n,&id)&&id==1&&n==2&&!authenticated); // Too short for a MAC.
 assert(reply(id,"{\"status\":200,\"body\":{}}",24));
 notifyOkay=false;poll(2);assert(notifyCalls==1&&notifications.empty());
 poll(21);assert(notifyCalls==1);notifyOkay=true;poll(22);assert(notifications.size()==1&&notifications.back().size()==20);
 poll(27);poll(32);assert(notifications.size()==3&&tx->value.empty()); // Read never exposes response.
 rx->write(one.data,one.length,peer);poll(40);assert(!receiveRequest(text,sizeof(text),&n,&id)&&counters().rxReplay==1);

 // Cross-checked vector (Python hmac and the browser use the same bytes):
 // key 00..0f, nonce 10..1f, id 0x0102, JSON below.
 const std::string json="{\"method\":\"POST\",\"path\":\"/api/mode\",\"form\":\"mode=auto\"}";
 const std::string good="c9b46eb0e49daa5192805110edee2be394f83a222255e6d0f8b794aca2bf775c";
 auto signedFrame=request(0x0102,good+json);rx->write(signedFrame.data,signedFrame.length,peer);poll(41);
 assert(receiveRequest(text,sizeof(text),&n,&id)&&id==0x0102&&authenticated&&n==json.size()&&std::string(text,n)==json&&text[n]==0);
 assert(reply(id,"{}",2));poll(42);
 std::string tampered=good;tampered[0]='d';
 auto wrong=request(0x0103,tampered+json);rx->write(wrong.data,wrong.length,peer);poll(50);
 assert(receiveRequest(text,sizeof(text),&n,&id)&&!authenticated&&std::string(text,n)==json);assert(reply(id,"{}",2));poll(51);
 auto upper=request(0x0104,"C9B46EB0E49DAA5192805110EDEE2BE394F83A222255E6D0F8B794ACA2BF775C"+json);
 rx->write(upper.data,upper.length,peer);poll(52);assert(receiveRequest(text,sizeof(text),&n,&id)&&!authenticated);assert(reply(id,"{}",2));poll(53);
 const unsigned unsignedBefore=counters().unsignedRequests;assert(unsignedBefore==3);

 // At the default MTU23/20-byte frame, 2048 bytes need 205 writes. A realistic
 // 30 ms acknowledged write + 5 ms client pacing exceeds 5 s but fits 15 s.
 std::string maximum(REQUEST_LIMIT,'m');
 for(size_t offset=0;offset<maximum.size();offset+=10){
  now=100+static_cast<uint32_t>(offset/10)*35;auto f=request(0x0105,maximum,offset,10);
  assert(f.length<=20);rx->write(f.data,f.length,peer);poll(now);
  if(offset+10<maximum.size())assert(!receiveRequest(text,sizeof(text),&n,&id));
 }
 assert(now>5000&&now<ASSEMBLY_MS&&receiveRequest(text,sizeof(text),&n,&id));
 assert(id==0x0105&&n==REQUEST_LIMIT-MAC_HEX&&std::string(text,n)==maximum.substr(MAC_HEX)&&!authenticated&&counters().assemblyTimeouts==0);
 assert(reply(id,"{}",2));poll(now+5);

 // Negotiated MTU cap, queue overflow and at most two frames drained per poll.
 peer.mtu=247;s->callbacks->onMTUChange(peer.mtu,peer);info->callbacks->onRead(info,peer);
 assert(info->value.find("\"maxFrame\":180")!=std::string::npos);
 std::string big(REQUEST_LIMIT,'a');now=8000;
 for(unsigned i=0;i<5;++i){auto f=request(0x0106,big,i*170);rx->write(f.data,f.length,peer);}
 assert(queue->items.size()==4&&counters().rxQueueDrops==1);poll(8001);assert(queue->items.size()==2);
 poll(8002);assert(queue->items.empty()); // Missing dropped piece must expire, never execute.
 poll(22999);assert(counters().assemblyTimeouts==0);
 poll(23000);assert(counters().assemblyTimeouts==1&&!receiveRequest(text,sizeof(text),&n,&id));
 auto four=request(0x0107,"{}");now=23100;rx->write(four.data,four.length,peer);poll(23100);
 assert(receiveRequest(text,sizeof(text),&n,&id)&&id==0x0107);
 // No reply can cross disconnect/reconnect, including recycled handles/IDs.
 s->callbacks->onDisconnect(s,peer,0);s->callbacks->onConnect(s,peer);
 assert(!reply(0x0107,"{}",2));tx->callbacks->onSubscribe(tx,peer,1);
 // A MAC valid on the previous connection is not valid with the new nonce.
 info->callbacks->onRead(info,peer);assert(info->value.find("101112131415161718191a1b1c1d1e1f")==std::string::npos);
 now=23100;rx->write(signedFrame.data,signedFrame.length,peer);poll(23100);
 assert(receiveRequest(text,sizeof(text),&n,&id)&&id==0x0102&&!authenticated);assert(reply(id,"{}",2));
 for(uint32_t t=23100;t<23101+50;++t)poll(t); // Drain before the next scenario.
 s->callbacks->onDisconnect(s,peer,0);s->callbacks->onConnect(s,peer);tx->callbacks->onSubscribe(tx,peer,1);
 now=23101;rx->write(one.data,one.length,peer);poll(23101);assert(receiveRequest(text,sizeof(text),&n,&id)&&id==1);
 assert(reply(id,std::string(RESPONSE_LIMIT,'r').c_str(),RESPONSE_LIMIT));
 poll(23102);assert(notifications.back().size()==180); // Actual MTU-sized emission, not only INFO.
 notifyOkay=false;unsigned stalled=notifyCalls;
 for(uint32_t t=23122;t<53101;t+=20)poll(t);
 poll(53101);assert(counters().responseTimeouts==1&&notifyCalls<=stalled+1500);
 stalled=notifyCalls;poll(58000);assert(notifyCalls==stalled); // Finite retry deadline.

 // Old queued frames are generation-bound, not trusted after handle reuse.
 now=58001;auto two=request(2,"{}");rx->write(two.data,two.length,peer);
 s->callbacks->onDisconnect(s,peer,0);s->callbacks->onConnect(s,peer);poll(58002);
 assert(!receiveRequest(text,sizeof(text),&n,&id)&&counters().rxStale>=1);
 tx->callbacks->onSubscribe(tx,peer,1);
 now=58003;rx->write(one.data,one.length,peer);poll(73003);assert(!receiveRequest(text,sizeof(text),&n,&id)); // Queue age.
 now=73004;rx->write(one.data,one.length,peer);poll(73004);assert(receiveRequest(text,sizeof(text),&n,&id));
 // Notifications follow fresh host data for the owner handle, not callbacks.
 notifyOkay=true;assert(reply(id,"{}",2));unsigned beforeHandle=notifyCalls;
 s->peerInfo.handle=99;poll(73020);assert(notifyCalls==beforeHandle);
 s->peerInfo=peer;poll(73025);assert(notifyCalls==beforeHandle+1);
 s->callbacks->onDisconnect(s,peer,0);assert(!reply(id,"{}",2)&&!connected());
 assert(counters().connections==4&&counters().disconnects==4);

 // A silent client cannot hold the single slot: one owner-task disconnect
 // after IDLE_MS without RX frames, not a tight loop. Any write resets it.
 now=80000;s->callbacks->onConnect(s,peer);unsigned disconnectBefore=s->disconnections;
 poll(80000+IDLE_MS-1);assert(s->disconnections==disconnectBefore);
 poll(80000+IDLE_MS);assert(s->disconnections==disconnectBefore+1&&counters().idleDisconnects==1);
 poll(80000+IDLE_MS+5000);assert(s->disconnections==disconnectBefore+1);
 s->callbacks->onDisconnect(s,peer,0);
 now=300000;s->callbacks->onConnect(s,peer);poll(300000);
 now=300000+IDLE_MS-10;auto ping=request(1,"{}");rx->write(ping.data,ping.length,peer);poll(now);
 assert(receiveRequest(text,sizeof(text),&n,&id));assert(reply(id,"{}",2));
 poll(300000+IDLE_MS);poll(300000+2*IDLE_MS-11);assert(s->disconnections==disconnectBefore+1);
 poll(300000+2*IDLE_MS-10);assert(s->disconnections==disconnectBefore+2);
 s->callbacks->onDisconnect(s,peer,0);
 // Idle deadline across millis wrap.
 now=UINT32_MAX-1000;s->callbacks->onConnect(s,peer);
 poll(IDLE_MS-1002);assert(s->disconnections==disconnectBefore+2);
 poll(IDLE_MS-1001);assert(s->disconnections==disconnectBefore+3);
 s->callbacks->onDisconnect(s,peer,0);
 // A transient driver rejection retries at 1 s spacing, never every tick.
 now=100000;s->callbacks->onConnect(s,peer);s->disconnectOkay=false;
 poll(100000+IDLE_MS);assert(s->disconnections==disconnectBefore+4);
 poll(100000+IDLE_MS+999);assert(s->disconnections==disconnectBefore+4);
 s->disconnectOkay=true;poll(100000+IDLE_MS+1000);assert(s->disconnections==disconnectBefore+5);
 poll(100000+IDLE_MS+3000);assert(s->disconnections==disconnectBefore+5);
 s->callbacks->onDisconnect(s,peer,0);
 // Advertising data is refreshed by the owner even if the GAP state says
 // active; the payload setters support live updates without stop/start.
 auto& adv=NimBLEDevice::adv;
 const unsigned initialStarts=adv.startCalls;
 const unsigned initialAdvertisementCalls=adv.advertisementCalls,initialScanResponseCalls=adv.scanResponseCalls;
 assert(advertising() && counters().lastDisconnectReason==0);
 assert(!s->advertiseOnDisconnectValue); // Disconnect restarts have a single owner.
 adv.advertisement={};adv.scanResponse={};
 poll(200000);assert(adv.startCalls==initialStarts && advertising());
 assert(adv.advertisement.service==SERVICE_UUID&&adv.advertisement.flags==BLE_HS_ADV_F_DISC_GEN);
 assert(adv.scanResponse.name=="Aqua-Test");
 assert(counters().advertisingRestartAttempts==0&&counters().advertisingRestartFailures==0);

 // Advertisement-data setter failure while active is retried with both
 // setters; it must not stop/restart advertising or disconnect the peer.
 const unsigned disconnectCalls=s->disconnections;
 adv.advertisementOkay=false;poll(205000);
 assert(adv.startCalls==initialStarts&&adv.stopCalls==0&&s->disconnections==disconnectCalls&&advertising());
 assert(adv.advertisementCalls==initialAdvertisementCalls+2&&adv.scanResponseCalls==initialScanResponseCalls+2);
 assert(counters().advertisingDataFailures==1);
 adv.advertisementOkay=true;poll(210000);
 assert(adv.startCalls==initialStarts&&adv.stopCalls==0&&s->disconnections==disconnectCalls&&advertising());
 assert(adv.advertisementCalls==initialAdvertisementCalls+3&&adv.scanResponseCalls==initialScanResponseCalls+3);
 assert(counters().advertisingDataFailures==1);

 // Either application or stack connection state vetoes all refresh/start work.
 const unsigned advRefreshes=adv.advertisementCalls,scanRefreshes=adv.scanResponseCalls;
 now=210001;s->callbacks->onConnect(s,peer);poll(215000);
 assert(adv.advertisementCalls==advRefreshes&&adv.scanResponseCalls==scanRefreshes&&adv.startCalls==initialStarts&&adv.stopCalls==0);
 s->callbacks->onDisconnect(s,peer,0x213);
 s->connectedCount=1;poll(220000);
 assert(adv.advertisementCalls==advRefreshes&&adv.scanResponseCalls==scanRefreshes&&adv.startCalls==initialStarts&&adv.stopCalls==0);
 s->connectedCount=0;

 // A partial payload failure never starts inactive advertising; next retry
 // invokes both setters again before attempting start.
 adv.started=false;adv.scanResponseOkay=false;
 poll(225000);
 assert(adv.startCalls==initialStarts&&!advertising()&&adv.advertisementCalls==advRefreshes+1&&adv.scanResponseCalls==scanRefreshes+1);
 assert(counters().advertisingRestartAttempts==0&&counters().advertisingRestartFailures==0);
 assert(counters().advertisingDataFailures==2);
 adv.scanResponseOkay=true;poll(229999);
 assert(adv.startCalls==initialStarts);
 poll(230000);assert(adv.startCalls==initialStarts+1&&advertising());
 assert(adv.advertisementCalls==advRefreshes+2&&adv.scanResponseCalls==scanRefreshes+2);
 assert(counters().advertisingRestartAttempts==1&&counters().advertisingRestartFailures==0);
 assert(counters().advertisingDataFailures==2);
 s->callbacks->onDisconnect(s,peer,0x213);
 assert(counters().lastDisconnectReason==0x213);
 // Failed starts stay rate limited across millis wraparound.
 adv.started=false;adv.startOkay=false;poll(UINT32_MAX-2000);
 assert(adv.startCalls==initialStarts+2);
 poll(2998);assert(adv.startCalls==initialStarts+2);
 adv.startOkay=true;poll(2999);
 assert(adv.startCalls==initialStarts+3&&advertising());
 assert(counters().advertisingRestartAttempts==3&&counters().advertisingRestartFailures==1);
 // A new stack connection arriving during data refresh vetoes the later start.
 adv.started=false;
 const unsigned beforeRaceStarts=adv.startCalls;
 adv.afterScanResponse=[](){NimBLEDevice::server->connectedCount=1;};
 poll(9000);
 assert(adv.startCalls==beforeRaceStarts&&adv.stopCalls==0);
 adv.afterScanResponse=nullptr;s->connectedCount=0;
 // Status broadcast: stored by the owner task, pushed with the next refresh
 // next to the name; oversize or empty data is refused and keeps the old one.
 adv.started=true;poll(20000);
 blebroadcast::Snapshot snapshot;snapshot.sensorOk=true;snapshot.temperature=25.64f;snapshot.humidity=34.3f;snapshot.mode=2;
 uint8_t packet[blebroadcast::MANUFACTURER_SIZE];blebroadcast::encode(snapshot,packet);
 assert(setBroadcast(packet,sizeof(packet)));
 poll(24999);assert(adv.scanResponse.manufacturer.empty()); // Not before the refresh interval.
 poll(25000);assert(adv.scanResponse.manufacturer[3]==char(0x22)); // Sensor ok + auto.
 assert(adv.scanResponse.name=="Aqua-Test"&&adv.scanResponse.manufacturer.size()==blebroadcast::MANUFACTURER_SIZE);
 assert(std::memcmp(adv.scanResponse.manufacturer.data(),packet,blebroadcast::MANUFACTURER_SIZE)==0);
 assert(!setBroadcast(nullptr,sizeof(packet))&&!setBroadcast(packet,0));
 uint8_t tooLong[blebroadcast::SCAN_RESPONSE_LIMIT]={};assert(!setBroadcast(tooLong,sizeof(tooLong))); // Would overflow 31 bytes.
 snapshot.mode=1;blebroadcast::encode(snapshot,packet);assert(setBroadcast(packet,sizeof(packet)));
 poll(30000);assert(adv.scanResponse.manufacturer[3]==char(0x12)); // Sensor ok + manual.

 // Refuse a new client accepted while the stop command is completing.
 adv.afterStop=[](){NimBLEDevice::server->connectedCount=1;};
 assert(!suspend()&&ready()&&queue);
 adv.afterStop=nullptr;s->connectedCount=0;
 NimBLEDevice::failDeinit=true;
 assert(!suspend()&&ready()&&queue&&NimBLEDevice::server==s);
 poll(30001);assert(advertising()); // Failed stop leaves the existing stack recoverable.
 NimBLEDevice::failDeinit=false;
 assert(suspend()&&!ready()&&!connected()&&!advertising()&&!queue&&!NimBLEDevice::server);
 const unsigned stopped=NimBLEDevice::deinitCalls;
 assert(suspend()&&NimBLEDevice::deinitCalls==stopped);
 poll(31000);assert(!advertising()&&!queue);
 NimBLEDevice::failInit=true;assert(!resume()&&!queue);
 NimBLEDevice::failInit=false;
 adv.startOkay=false;assert(!resume()&&!queue&&!NimBLEDevice::server);
 adv.startOkay=true;assert(resume()&&resume()&&ready()&&advertising()&&queue&&queue->items.empty());
 assert(adv.minInterval==400&&adv.maxInterval==480&&adv.advertisement.service==SERVICE_UUID&&adv.scanResponse.name=="Aqua-Test");
 assert(adv.scanResponse.manufacturer.size()==sizeof(packet)&&std::memcmp(adv.scanResponse.manufacturer.data(),packet,sizeof(packet))==0);
 s=NimBLEDevice::server;rx=s->service->chars[0];info=s->service->chars[2];s->peerInfo=peer;
 s->callbacks->onConnect(s,peer);poll(31001);
 info->callbacks->onRead(info,peer);assert(info->value.find("1.4.0-ble")!=std::string::npos);
 rx->write(signedFrame.data,signedFrame.length,peer);poll(31002);
 assert(receiveRequest(text,sizeof(text),&n,&id)&&!authenticated); // No MAC crosses the new session.
 s->callbacks->onDisconnect(s,peer,0x213);
 assert(suspend()&&!queue);
 std::puts("PASS BLE adapter: protocol 2, bounded queues/deadlines, fresh nonces, payload-safe advertising and reversible idle-stack suspension");
}
'''


def run(name, source, temp, extra=()):
    cpp = temp / (name + '.cpp')
    binary = temp / name
    cpp.write_text(source)
    subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-Wall', '-Wextra', '-Werror',
                    '-fsanitize=address,undefined', '-fno-omit-frame-pointer', '-DLED_BLE_ONLY=1',
                    '-I', str(ROOT / 'src'), '-I', str(temp / 'include'), str(cpp),
                    *map(str, extra), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


with tempfile.TemporaryDirectory(prefix='aqualight-ble-') as directory:
    temp = Path(directory)
    includes = temp / 'include'
    (includes / 'freertos').mkdir(parents=True)
    for name, value in {'NimBLEDevice.h': NIMBLE, 'Arduino.h': '#pragma once\n#include <cstdint>\nuint32_t millis();\n',
                        'freertos/FreeRTOS.h': FREERTOS, 'freertos/queue.h': QUEUE,
                        'esp_random.h': RANDOM}.items():
        (includes / name).write_text(value)
    run('hmac', HMAC, temp)
    run('protocol', PROTOCOL, temp)
    run('adapter', ADAPTER, temp, [ROOT / 'src/ble_link.cpp'])
