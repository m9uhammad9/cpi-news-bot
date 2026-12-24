//+------------------------------------------------------------------+
//| XAUUSD Robot: botdagi strategiya signallarini MT5 da ochadi      |
//+------------------------------------------------------------------+
#property copyright "XAU/USD Signal"
#property version   "1.00"
#property strict

input string RobotKey     = "";      // Mini saytdagi kalit
input double Lot          = 0.01;    // Lot hajmi
input int    TakeProfit   = 1;       // Qaysi TP da yopish (1, 2 yoki 3)
input bool   UseDolivka   = true;    // Dolivka signalida yana bitta savdo ochish
input double MaxSpread    = 0.60;    // Ruxsat etilgan eng katta spred ($)
input string ServerUrl    = "https://cpi-news-bot-production.up.railway.app";

#define MAGIC       20261224
#define MAX_AGE     90       // signal bundan eski bo'lsa ochilmaydi (soniya)
#define MAX_MOVE    1.0      // narx kirishdan bundan uzoqlashgan bo'lsa ochilmaydi ($)
#define POLL_SEC    3

string lastMessage = "";
string broker = "";

void Say(string m)
{
   Comment("XAUUSD Robot\n", m);
   if(m != lastMessage) Print(m);
   lastMessage = m;
}

int OnInit()
{
   if(StringLen(RobotKey) < 8) { Alert("Mini saytdagi kalitni RobotKey ga yozing"); return INIT_PARAMETERS_INCORRECT; }
   if(TakeProfit < 1 || TakeProfit > 3 || Lot <= 0) { Alert("Lot yoki TakeProfit noto'g'ri"); return INIT_PARAMETERS_INCORRECT; }
   string company = AccountInfoString(ACCOUNT_COMPANY) + " " + AccountInfoString(ACCOUNT_SERVER);
   StringToLower(company);
   if(StringFind(company, "exness") >= 0) broker = "exness";
   else if(StringFind(company, "amarkets") >= 0) broker = "amarkets";
   else { Alert("Robot faqat Exness yoki AMarkets hisobida ishlaydi"); return INIT_FAILED; }
   if(AccountInfoInteger(ACCOUNT_MARGIN_MODE) != ACCOUNT_MARGIN_MODE_RETAIL_HEDGING) { Alert("Hedging turidagi hisob kerak"); return INIT_FAILED; }
   if(StringFind(_Symbol, "XAUUSD") < 0 && StringFind(_Symbol, "GOLD") < 0) { Alert("Robotni XAUUSD grafigiga qo'ying"); return INIT_FAILED; }
   EventSetTimer(POLL_SEC);
   Say("Ulanmoqda...");
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason) { EventKillTimer(); Comment(""); }

//--- serverdan so'rash
bool Fetch(string &body)
{
   char data[], result[];
   string headers = "X-Robot-Key: " + RobotKey + "\r\nX-Mt5-Account: " + IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN)) + "\r\n";
   headers += "X-Mt5-Broker: " + broker + "\r\n";
   string resultHeaders;
   ResetLastError();
   int code = WebRequest("GET", ServerUrl + "/api/mt5/signal", headers, 5000, data, result, resultHeaders);
   if(code == -1) { Say("Ulanib bo'lmadi (" + IntegerToString(GetLastError()) + "). Tools > Options > Expert Advisors da WebRequest ga " + ServerUrl + " ni qo'shing."); return false; }
   body = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   if(code != 200) { Say("Server: " + body); return false; }
   return true;
}

//--- shu signal bo'yicha ochiq savdolar soni
int CountPositions(string tag, double &sl, double &tp)
{
   int n = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if(PositionGetTicket(i) == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != MAGIC || PositionGetString(POSITION_COMMENT) != tag) continue;
      sl = PositionGetDouble(POSITION_SL);
      tp = PositionGetDouble(POSITION_TP);
      n++;
   }
   return n;
}

bool SpreadOk()
{
   return SymbolInfoDouble(_Symbol, SYMBOL_ASK) - SymbolInfoDouble(_Symbol, SYMBOL_BID) <= MaxSpread;
}

//--- broker qabul qiladigan ijro turi
ENUM_ORDER_TYPE_FILLING Filling()
{
   long modes = SymbolInfoInteger(_Symbol, SYMBOL_FILLING_MODE);
   if((modes & SYMBOL_FILLING_FOK) != 0) return ORDER_FILLING_FOK;
   if((modes & SYMBOL_FILLING_IOC) != 0) return ORDER_FILLING_IOC;
   return ORDER_FILLING_RETURN;
}

bool Execute(MqlTradeRequest &req)
{
   MqlTradeResult res = {};
   if(OrderSend(req, res) && (res.retcode == TRADE_RETCODE_DONE || res.retcode == TRADE_RETCODE_PLACED)) return true;
   Say("Savdo bajarilmadi: " + IntegerToString(res.retcode) + " " + res.comment);
   return false;
}

bool Send(bool buy, double sl, double tp, string tag)
{
   MqlTradeRequest req = {};
   req.action = TRADE_ACTION_DEAL;
   req.symbol = _Symbol;
   req.volume = Lot;
   req.type = buy ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   req.price = SymbolInfoDouble(_Symbol, buy ? SYMBOL_ASK : SYMBOL_BID);
   req.sl = sl;
   req.tp = tp;
   req.deviation = 300;
   req.magic = MAGIC;
   req.comment = tag;
   req.type_filling = Filling();
   return Execute(req);
}

void ClosePosition(ulong ticket)
{
   if(!PositionSelectByTicket(ticket)) return;
   bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
   MqlTradeRequest req = {};
   req.action = TRADE_ACTION_DEAL;
   req.position = ticket;
   req.symbol = _Symbol;
   req.volume = PositionGetDouble(POSITION_VOLUME);
   req.type = buy ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
   req.price = SymbolInfoDouble(_Symbol, buy ? SYMBOL_BID : SYMBOL_ASK);
   req.deviation = 300;
   req.magic = MAGIC;
   req.type_filling = Filling();
   Execute(req);
}

void MoveStop(ulong ticket, double sl, double tp)
{
   MqlTradeRequest req = {};
   req.action = TRADE_ACTION_SLTP;
   req.position = ticket;
   req.symbol = _Symbol;
   req.sl = sl;
   req.tp = tp;
   Execute(req);
}

//--- ochiq savdolarni bot holatiga moslash
void Manage(string tag, bool breakeven, bool closeNow)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != MAGIC || PositionGetString(POSITION_COMMENT) != tag) continue;
      if(closeNow) { ClosePosition(ticket); continue; }
      if(!breakeven) continue;
      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      double open = NormalizeDouble(PositionGetDouble(POSITION_PRICE_OPEN), _Digits);
      double sl = PositionGetDouble(POSITION_SL);
      double price = PositionGetDouble(POSITION_PRICE_CURRENT);
      if(buy && price > open && sl < open) MoveStop(ticket, open, PositionGetDouble(POSITION_TP));
      if(!buy && price < open && (sl > open || sl == 0)) MoveStop(ticket, open, PositionGetDouble(POSITION_TP));
   }
}

// qator: id|side|status|age|move|sl|tp1|tp2|tp3|be|dolivka
void Handle(string line)
{
   string f[];
   if(StringSplit(line, '|', f) != 11) return;
   string tag = "XR" + f[0];
   bool buy = f[1] == "BUY";
   string status = f[2];
   long age = StringToInteger(f[3]);
   double move = StringToDouble(f[4]);
   double slDist = StringToDouble(f[5]);
   double tpDist = StringToDouble(f[5 + TakeProfit]);
   bool breakeven = f[9] == "1";
   bool dolivka = f[10] == "1";

   Manage(tag, breakeven, status == "EXP" || status == "CANCEL");
   if(status != "OPEN") return;

   double sl = 0, tp = 0;
   int count = CountPositions(tag, sl, tp);
   string opened = "XR" + IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN)) + "_" + f[0];
   string added = opened + "_D";

   // bitta signal faqat bir marta ochiladi (robot qayta ishga tushsa ham)
   if(count == 0 && !GlobalVariableCheck(opened))
   {
      if(age > MAX_AGE || MathAbs(move) > MAX_MOVE || slDist <= 0 || tpDist <= 0 || !SpreadOk()) return;
      double price = SymbolInfoDouble(_Symbol, buy ? SYMBOL_ASK : SYMBOL_BID);
      double dir = buy ? 1 : -1;
      GlobalVariableSet(opened, 1);
      Send(buy, NormalizeDouble(price - dir * slDist, _Digits), NormalizeDouble(price + dir * tpDist, _Digits), tag);
      return;
   }
   if(UseDolivka && dolivka && count == 1 && !GlobalVariableCheck(added) && SpreadOk())
   {
      double price = SymbolInfoDouble(_Symbol, buy ? SYMBOL_ASK : SYMBOL_BID);
      // narx hali SL va TP orasida bo'lsa
      if(price > MathMin(sl, tp) && price < MathMax(sl, tp))
      {
         GlobalVariableSet(added, 1);
         Send(buy, sl, tp, tag);
      }
   }
}

void OnTimer()
{
   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED))
   { Say("Algo Trading o'chiq. Yuqoridagi Algo Trading tugmasini yoqing."); return; }
   string body;
   if(!Fetch(body)) return;
   string lines[];
   int n = StringSplit(body, '\n', lines);
   if(n < 1 || lines[0] != "OK") { Say("Server javobi tushunarsiz"); return; }
   Say("Ulandi. Signal kutilyapti. Lot: " + DoubleToString(Lot, 2));
   for(int i = 1; i < n; i++) Handle(lines[i]);
}
//+------------------------------------------------------------------+
