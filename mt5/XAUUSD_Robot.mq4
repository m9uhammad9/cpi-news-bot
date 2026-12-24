//+------------------------------------------------------------------+
//| XAUUSD Robot: botdagi strategiya signallarini MT4 da ochadi      |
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
   string company = AccountCompany() + " " + AccountServer();
   StringToLower(company);
   if(StringFind(company, "exness") >= 0) broker = "exness";
   else if(StringFind(company, "amarkets") >= 0) broker = "amarkets";
   else { Alert("Robot faqat Exness yoki AMarkets hisobida ishlaydi"); return INIT_FAILED; }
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
   string headers = "X-Robot-Key: " + RobotKey + "\r\nX-Mt5-Account: " + IntegerToString(AccountNumber()) + "\r\n";
   headers += "X-Mt5-Broker: " + broker + "\r\n";
   string resultHeaders;
   ResetLastError();
   int code = WebRequest("GET", ServerUrl + "/api/mt5/signal", headers, 5000, data, result, resultHeaders);
   if(code == -1) { Say("Ulanib bo'lmadi (" + IntegerToString(GetLastError()) + "). Tools > Options > Expert Advisors da WebRequest ga " + ServerUrl + " ni qo'shing."); return false; }
   body = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   if(code != 200) { Say("Server: " + body); return false; }
   return true;
}

//--- robotning shu signal bo'yicha ochiq savdosi tanlanadimi
bool Mine(int i, string tag)
{
   if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) return false;
   return OrderSymbol() == _Symbol && OrderMagicNumber() == MAGIC && StringFind(OrderComment(), tag) == 0
          && (OrderType() == OP_BUY || OrderType() == OP_SELL);
}

int CountPositions(string tag, double &sl, double &tp)
{
   int n = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      if(!Mine(i, tag)) continue;
      sl = OrderStopLoss();
      tp = OrderTakeProfit();
      n++;
   }
   return n;
}

bool SpreadOk()
{
   return SymbolInfoDouble(_Symbol, SYMBOL_ASK) - SymbolInfoDouble(_Symbol, SYMBOL_BID) <= MaxSpread;
}

bool Send(bool buy, double sl, double tp, string tag)
{
   RefreshRates();
   int ticket = OrderSend(_Symbol, buy ? OP_BUY : OP_SELL, Lot, buy ? Ask : Bid, 300, sl, tp, tag, MAGIC, 0, clrNONE);
   if(ticket < 0) { Say("Savdo ochilmadi: " + IntegerToString(GetLastError())); return false; }
   return true;
}

//--- ochiq savdolarni bot holatiga moslash
void Manage(string tag, bool breakeven, bool closeNow)
{
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      if(!Mine(i, tag)) continue;
      RefreshRates();
      bool buy = OrderType() == OP_BUY;
      if(closeNow)
      {
         if(!OrderClose(OrderTicket(), OrderLots(), buy ? Bid : Ask, 300, clrNONE)) Say("Yopilmadi: " + IntegerToString(GetLastError()));
         continue;
      }
      if(!breakeven) continue;
      double open = NormalizeDouble(OrderOpenPrice(), _Digits);
      double sl = OrderStopLoss();
      bool move = (buy && Bid > open && sl < open) || (!buy && Ask < open && (sl > open || sl == 0));
      if(move && !OrderModify(OrderTicket(), OrderOpenPrice(), open, OrderTakeProfit(), 0, clrNONE)) Say("SL surilmadi: " + IntegerToString(GetLastError()));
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
   string opened = "XR" + IntegerToString(AccountNumber()) + "_" + f[0];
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
