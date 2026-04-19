手续费
polymarket(极少): 仅polygon chain transaction fee(约0.001USDT)，无taker市价吃单费用也无maker限价挂单费
opinion(较大): BNB chain fee(约0.05USDT) + 市价吃单taker fee(买卖都固定0.5 USDT)，限价挂单无maker fee包括被动成交
limitless(较少): Base chain transaction fee(约0.01USDT) + 成交费0.25%

规则
yesPrice: 买yes每100shares的价格(隐含该outcome发生的概率)
noPrice: 买no每100shares的价格(隐含该outcome不发生的概率)
在预测市场中，对于一个事件的一个结果，yes和no是互斥的，用低于100美元的成本买入100对shares（yes和no各100个），然后无论结果如何，我们都会得到100美元，从而获利。
对于同一平台同一事件同一outcome来说，同一时刻yesPrice+noPrice约等于100(由于订单薄模式实际值约101)，即两者概率总和约为100%，所以同一平台基本无法套利

若多个平台都有xxxx事件，每个平台关于xxxx事件有相同的outcome "2026"
且每个平台的"2026" outcome的(yesPrice,noPrice)价格存在少量差值
1. 同事件同outcome跨平台套利，找出多个平台之间(yesPrice,noPrice)之和最小的组合(必须是不同平台)
    流动性充足(弃用)：
    yesPrice + noPrice < 100-threshold(套利扫描的阈值)
    &
    100-(yesPrice+noPrice)-手续费(yesPrice和noPrice所在平台的手续费)>0或者利润阈值
    上面是流动性充足的情况，就可以取最低的yesPrice,noPrice作为套利组合，但目前大多市场流动性深度都不足且存在断层，所以上面方案暂时弃用

    流动性不足(采用)：
    先获取每个平台该事件该outcome的(yesPrice,noPrice)订单薄，在订单薄中找到动态最优的组合(流动性深度优先)，即在保证yesPrice + noPrice < 100-threshold的前提下以允许的动态yesPrice,noPrice范围内在订单薄中找到最优的流动性且经计算盈利最大的组合。



