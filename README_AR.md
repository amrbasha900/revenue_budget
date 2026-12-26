# Revenue Budget · دليل التشغيل

تطبيق Frappe / ERPNext 15 لتخطيط المبيعات والتكلفة الشهرية. هو خطة فقط: لا يكتب أي قيد في `GL Entry` أو `Stock Ledger Entry` ولا ينشئ أي مستند مالي.

## ما الذي يملكه التطبيق

| الجزء | المستند أو الصفحة | الدور |
|---|---|---|
| خطة مبيعات العميل | `Customer Revenue Budget` | موازنة واحدة لكل شركة وعميل وشهر، بمراجعات محفوظة |
| تعديل المعتمد | `Revenue Budget Change Request` | كل تعديل على موازنة معتمدة ينشئ مراجعة جديدة |
| تعديل جماعي | `Revenue Budget Bulk Update` | نسبة على الكميات أو الأسعار لشهر كامل |
| استيراد | `Revenue Budget Import` | ملف Excel أو CSV، أو نسخ شهر سابق |
| الاتفاق التجاري | `Revenue Commercial Plan` | خصومات الاتفاق والشرائح وتوقع التحصيل |
| تكلفة الشهر | `Item Cost Plan` | إجماليات وحصص مستوردة وتكلفة الأصناف |
| القراءة المشتركة | `revenue_budget.api.epm_v1.read_approved_plan` | ما تقرأه المالية (Financial Budget) |
| التقارير | `Item Income Statement` وتقارير المزيج والملخص | عرض الخطة |
| الأدوات | صفحة `Revenue Budget Tools` | مدخل واحد لكل ما سبق |

## التثبيت والترقية

```bash
bench --site SITE migrate
bench --site SITE clear-cache
```

`migrate` يشغّل الباتش `revenue_budget.patches.fill_budget_identity_fields` مرة واحدة. الباتش يملأ الحقول الجديدة في الموازنات الموجودة: الفترة، القناة (محلي)، مجموعة العميل والمنطقة، السلسلة، هوية كل سطر، ومركز التكلفة وحساب الإيراد إن وُجدا. لا يغيّر أي قيمة أدخلها المستخدم، ويمكن إعادة تشغيله بأمان.

للمعاينة قبل التشغيل دون أي كتابة:

```bash
bench --site SITE execute revenue_budget.maintenance.backfill_budgets --kwargs "{'dry_run': True}"
```

جرّب على موقع اختبار قبل الإنتاج.

## الإعداد

1. **حساب الإيراد ومركز تكلفة المنتج.** يُقرآن من `Item Defaults` في بطاقة الصنف لنفس الشركة، وإن غاب أحدهما يُقرأ من `Item Group Defaults`. الأولوية للصنف ثم مجموعته. بعد ضبط الافتراضات استخدم بطاقة "ملء الحسابات ومراكز التكلفة الناقصة" في صفحة الأدوات لملء السطور الفارغة فقط.
2. **قناة البيع.** خانة `Is Export` على رأس الموازنة. الموازنة إما محلي أو تصدير، وتُقترح القيمة من آخر موازنة لنفس العميل.
3. **`Revenue Budget Settings`.** كميات بوحدات صحيحة عند التعديل بالنسبة، مجموعة أصناف مواد التعبئة (لفصل التعبئة عن الخامات عند القراءة من BOM)، والسماح للمُعد باعتماد خطة التكلفة (مغلق افتراضيًا).
4. **الصلاحيات.** `Sales Manager` و`Accounts Manager` يعدّون ويعتمدون الموازنات. `Accounts User` يعد خطة التكلفة و`Accounts Manager` يعتمدها. كل التقارير والقراءة تحترم `User Permission` على العميل والشركة.

## دورة الشهر

1. **المبيعات.** أدخل موازنات العملاء يدويًا أو من "استيراد خطة المبيعات" أو "نسخ شهر سابق". الاستيراد يعرض معاينة بكل مشكلة برقم الصف والعمود، ولا يحفظ شيئًا حتى يصبح الملف سليمًا، وينشئ مسودات فقط.
2. **الاعتماد.** اعتمد كل موازنة. أي تعديل بعد الاعتماد يكون بطلب تعديل أو بتعديل جماعي، وكلاهما ينشئ مراجعة جديدة ويحفظ القديمة.
3. **التكلفة.** أنشئ `Item Cost Plan` للشهر، أدخل تكلفة الخامات والتعبئة للوحدة (يدويًا بسبب موثق أو من BOM الافتراضي)، ثم استورد ملف التكلفة ذي الورقتين `Totals` و`Shares`. كل إجمالي يجب أن يساوي حصصه مضافًا إليها المتبقي المعتمد بالقرش.
4. **المراجعة.** "مراجعة جاهزية الشهر" تعرض ما ينقص. ثم راجع `Item Income Statement`.
5. **القراءة.** تقرأ المالية الشهر من `read_approved_plan`.

## ملفات الاستيراد

**المبيعات** (ورقة واحدة): `source_row_id, company, fiscal_year, budget_month, customer, customer_category, item_code, sales_channel, uom, planned_qty, currency, exchange_rate, planned_rate, discount_mode, discount_value, planned_return_quantity, source_value, source_value_basis`. الإلزامي: العميل والصنف والكمية والسعر. `discount_mode` هو `PERCENT` أو `UNIT_AMOUNT`. `sales_channel` هو `LOCAL` أو `EXPORT`. عند وحدة غير وحدة المخزون تُحوَّل الكمية والسعر مع ثبات قيمة السطر. `source_row_id` يصبح هوية السطر، وبه تشير حصص التكلفة إلى سطر البيع.

**التكلفة** (ورقتان):
- `Totals`: `line_id, source_ref, account, original_cost_center, financial_cost_center, cost_type, treatment, monthly_amount, retained_amount, retained_reason, retained_destination`. `treatment` هو `ELIGIBLE_CONVERSION` أو `SELLING`.
- `Shares`: `share_id, source_line_id, item_code, amount, stock_uom, quantity_basis, quantity, receiving_cost_center, sales_row_id, customer, sales_channel`.

الحساب ومركز التكلفة يُكتبان بالمعرف الكامل للشركة أو برقمهما إن كان فريدًا داخل الشركة. الصيغ مرفوضة في الملفين.

## حساب التكلفة

بلا ساعات. تكلفة إنتاج الصنف = كمية الإنتاج الجيد × (خامات الوحدة + تعبئة الوحدة) + حصص التحويل المستوردة. الافتتاحي يأتي من ختامي خطة الشهر السابق المعتمدة، أو يُدخل يدويًا لأول شهر. افتراض التخطيط للشهر: الافتتاحي وإنتاج الشهر متاحان قبل بيع الشهر، فيُقيَّم المباع بالمتوسط المرجح للاثنين. كمية الإنتاج تأتي من ملف التكلفة (`GOOD_OUTPUT`) أو تُدخل يدويًا، وإلا تُحسب من المبيعات والختامي المستهدف ناقص الافتتاحي.

بيع يتجاوز المتاح، تكلفة تحويل بلا إنتاج، وصنف مباع بلا تكلفة: كلها استثناءات تمنع الاعتماد، ولا تتحول إلى صفر صامت.

## عقد القراءة `epm.v1`

```python
from revenue_budget.api.epm_v1 import read_approved_plan
result = read_approved_plan(company, "2027-01-01", "2027-01-31")
result = read_approved_plan(company, "2027-01-01", "2027-01-31", manifest=result["manifest"])
```

- الفترة شهور كاملة. كل شهر بلا مبيعات معتمدة يظهر كفجوة في `issues`.
- `signed_base_amount` هو الأثر على الربح بعملة الشركة: الإيراد موجب، والخصم والمرتجع والمصروف سالب، ومقابل تحميل المصنع موجب.
- الطبقات: `POSTING` مبلغ مالي ينتظر ربط المالية. `ATTRIBUTION` إسناد لسطر بيع. `COMPONENT` تفكيك تكلفة المباع. `DRIVER` كميات وأسس لا تُجمع ماليًا.
- عند تمرير `manifest`: إن لم تعد المستندات المذكورة هي المعتمدة، تعود `status = MANIFEST_MISMATCH` بلا سطور. لا رجوع صامت لأحدث نسخة.
- القراءة ترفض المستخدم الذي لا يرى كل موازنات الشهر، ولا تكتب شيئًا.

قيم `event` و`statement_line` الحالية اقتراح من هذا التطبيق وتُثبَّت مع فريق Financial Budget:

| الطبقة | `event` | `statement_line` |
|---|---|---|
| POSTING | `SALES_GROSS`, `LINE_DISCOUNT`, `SALES_RETURN`, `COMMERCIAL_DISCOUNT` | `GROSS`, `DISCOUNT`, `RETURNS`, `COMMERCIAL_DISCOUNT` |
| POSTING | `FACTORY_EXPENSE`, `ABSORPTION` | `<TYPE>_EXPENSE`, `<TYPE>_ABSORBED` |
| POSTING | `COGS`, `SELLING_EXPENSE` | `COGS`, نوع التكلفة مثل `FREIGHT` |
| ATTRIBUTION | `COGS_SALE`, `SELLING_SHARE`, `RETAINED` | `COGS`, نوع التكلفة |
| COMPONENT | `COGS_COMPONENT` | `RAW`, `PACK`, `LABOR`, `POWER`, `DEP`, `OPENING` |
| DRIVER | `SALES_QTY`, `CONVERSION_SHARE`, `OPENING_STOCK`, `PRODUCTION`, `CLOSING_STOCK` | `QTY`, نوع التكلفة، اسم الحدث |

## حدود معروفة

- **نصيب الإدارة وربح التشغيل** يملكهما Financial Budget. يظهران في `Item Income Statement` "غير متاح" حتى تتوفر نسخته المنشورة. ليسا صفرًا.
- **الخطة التجارية** تدعم السنة المالية من 1 يناير إلى 31 ديسمبر بأي اسم. غير ذلك يُرفض برسالة واضحة.
- **خصم الاتفاق بعملة أجنبية** يوزَّع بعملة الشركة ثم يُحوَّل لعملة الموازنة، فقد يختلف قرش في العملة الأجنبية.
- **تكلفة BOM** تؤخذ من `BOM Explosion Item` بأسعار الـ BOM نفسها. حقلا `buying_price_list` و`price_date` في خطة التكلفة للتوثيق فقط الآن.
- **المتوسط المتحرك** يُحسب مرة واحدة للشهر بالافتراض المذكور، لا حركة بحركة.
- **المرتجع** يُخصم من كمية البيع عند حساب التكلفة على أنه عاد لمخزون صالح. لا يوجد فصل للتالف أو لمرتجع شهور سابقة.
- **قناة البيع** على مستوى الموازنة. نفس العميل لا يكون محليًا وتصديرًا في شهر واحد.

## الرجوع

- الكود: ارجع للفرع السابق ثم `bench --site SITE migrate`. الحقول الجديدة تبقى في قاعدة البيانات بلا أثر على الكود القديم.
- الباتش لا يغيّر قيمًا مدخلة، فلا يحتاج عكسًا. الحقول التي ملأها محسوبة ويمكن إعادة حسابها.
- المستندات المعتمدة لا تُحذف ولا تُلغى مباشرة: الموازنة تُلغى بطلب إلغاء، وخطة التكلفة تُستبدل بمراجعة.
