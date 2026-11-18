"""Собирает выгрузку конфигурации 1С (XML, формат 2.20 платформы 8.3) из описаний ниже и модулей в 1c/src.

Конфигурация «Лимиты клиентов»:
  Справочник.Клиенты            - лимиты клиента, ведутся в 1С
  РегистрСведений.СводкаОпераций - сводка из сервиса за сутки (измерения Клиент, Дата)
  Константа.КаталогОбмена        - папка exchange проекта
  ОбщийМодуль.ОбменССервисом      - выгрузка справочника и загрузка сводки (CSV)
  ОбщиеКоманды ВыгрузитьКлиентов, ЗагрузитьСводку и подсистема «Лимиты»

Идентификаторы объектов вычисляются из имён (uuid5), поэтому выгрузка при каждой сборке одинаковая.
Запуск: python3 1c/make_config.py <папка выгрузки>   (вызывается из 1c/build.sh)
"""
import shutil
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "src"
NAMESPACE = uuid.UUID("6f1c0f62-7a3e-4f0e-9d6c-1c0de0001c00")
NS = ('xmlns="http://v8.1c.ru/8.3/MDClasses" xmlns:app="http://v8.1c.ru/8.2/managed-application/core" '
      'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" '
      'xmlns:cmi="http://v8.1c.ru/8.2/managed-application/cmi" xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" '
      'xmlns:lf="http://v8.1c.ru/8.2/managed-application/logform" xmlns:style="http://v8.1c.ru/8.1/data/ui/style" '
      'xmlns:sys="http://v8.1c.ru/8.1/data/ui/fonts/system" xmlns:v8="http://v8.1c.ru/8.1/data/core" '
      'xmlns:v8ui="http://v8.1c.ru/8.1/data/ui" xmlns:web="http://v8.1c.ru/8.1/data/ui/colors/web" '
      'xmlns:win="http://v8.1c.ru/8.1/data/ui/colors/windows" xmlns:xen="http://v8.1c.ru/8.3/xcf/enums" '
      'xmlns:xpr="http://v8.1c.ru/8.3/xcf/predef" xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" '
      'xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
      'version="2.20"')


def uid(*parts):
    return str(uuid.uuid5(NAMESPACE, "/".join(parts)))


def syn(text):
    return f"<v8:item><v8:lang>ru</v8:lang><v8:content>{text}</v8:content></v8:item>"


def number(digits, fraction):
    return (f"<v8:Type>xs:decimal</v8:Type><v8:NumberQualifiers><v8:Digits>{digits}</v8:Digits>"
            f"<v8:FractionDigits>{fraction}</v8:FractionDigits><v8:AllowedSign>Nonnegative</v8:AllowedSign>"
            "</v8:NumberQualifiers>")


def string(length):
    return (f"<v8:Type>xs:string</v8:Type><v8:StringQualifiers><v8:Length>{length}</v8:Length>"
            "<v8:AllowedLength>Variable</v8:AllowedLength></v8:StringQualifiers>")


BOOLEAN = "<v8:Type>xs:boolean</v8:Type>"
DATE = ("<v8:Type>xs:dateTime</v8:Type><v8:DateQualifiers><v8:DateFractions>Date</v8:DateFractions>"
        "</v8:DateQualifiers>")
CLIENT_REF = "<v8:Type>cfg:CatalogRef.Клиенты</v8:Type>"


def generated(owner, kinds):
    return "".join(
        f'<xr:GeneratedType name="{kind}.{owner}" category="{category}">'
        f"<xr:TypeId>{uid(owner, kind, 'type')}</xr:TypeId><xr:ValueId>{uid(owner, kind, 'value')}</xr:ValueId>"
        "</xr:GeneratedType>" for kind, category in kinds)


def field(tag, owner, name, title, typ, extra=""):
    return (f'<{tag} uuid="{uid(owner, name)}"><Properties><Name>{name}</Name><Synonym>{syn(title)}</Synonym>'
            f"<Comment/><Type>{typ}</Type>{extra}</Properties></{tag}>")


def write(out, rel, body):
    path = out / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('﻿<?xml version="1.0" encoding="UTF-8"?>\n' + f"<MetaDataObject {NS}>{body}</MetaDataObject>",
                    encoding="utf-8")


def module(out, rel, src_name):
    path = out / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("﻿" + (SRC / src_name).read_text(encoding="utf-8"), encoding="utf-8")


def catalog(out):
    fields = "".join([
        field("Attribute", "Клиенты", "ЛимитОперации", "Лимит на операцию, руб.", number(15, 2)),
        field("Attribute", "Клиенты", "ДневнойЛимит", "Дневной лимит, руб.", number(15, 2)),
        field("Attribute", "Клиенты", "МесячныйЛимит", "Месячный лимит, руб.", number(15, 2)),
        field("Attribute", "Клиенты", "Заблокирован", "Заблокирован", BOOLEAN),
    ])
    kinds = [("CatalogObject", "Object"), ("CatalogRef", "Ref"), ("CatalogSelection", "Selection"),
             ("CatalogList", "List"), ("CatalogManager", "Manager")]
    write(out, "Catalogs/Клиенты.xml", f"""<Catalog uuid="{uid('Клиенты')}">
<InternalInfo>{generated('Клиенты', kinds)}</InternalInfo>
<Properties><Name>Клиенты</Name><Synonym>{syn('Клиенты')}</Synonym><Comment/>
<Hierarchical>false</Hierarchical><CodeLength>10</CodeLength><DescriptionLength>150</DescriptionLength>
<CodeType>String</CodeType><CodeAllowedLength>Variable</CodeAllowedLength><CheckUnique>true</CheckUnique>
<Autonumbering>false</Autonumbering><DefaultPresentation>AsDescription</DefaultPresentation>
<ObjectPresentation>{syn('Клиент')}</ObjectPresentation></Properties>
<ChildObjects>{fields}</ChildObjects></Catalog>""")


def register(out):
    dims = "".join([
        field("Dimension", "СводкаОпераций", "Клиент", "Клиент", CLIENT_REF),
        field("Dimension", "СводкаОпераций", "Дата", "Дата", DATE),
    ])
    res = "".join([
        field("Resource", "СводкаОпераций", "Операций", "Операций", number(10, 0)),
        field("Resource", "СводкаОпераций", "Одобрено", "Одобрено", number(10, 0)),
        field("Resource", "СводкаОпераций", "Отклонено", "Отклонено", number(10, 0)),
        field("Resource", "СводкаОпераций", "НаПроверке", "На проверке", number(10, 0)),
        field("Resource", "СводкаОпераций", "СуммаОдобренных", "Сумма одобренных, руб.", number(15, 2)),
        field("Resource", "СводкаОпераций", "ОстатокДневногоЛимита", "Остаток дневного лимита, руб.", number(15, 2)),
    ])
    kinds = [("InformationRegisterRecord", "Record"), ("InformationRegisterManager", "Manager"),
             ("InformationRegisterSelection", "Selection"), ("InformationRegisterList", "List"),
             ("InformationRegisterRecordSet", "RecordSet"), ("InformationRegisterRecordKey", "RecordKey"),
             ("InformationRegisterRecordManager", "RecordManager")]
    write(out, "InformationRegisters/СводкаОпераций.xml", f"""<InformationRegister uuid="{uid('СводкаОпераций')}">
<InternalInfo>{generated('СводкаОпераций', kinds)}</InternalInfo>
<Properties><Name>СводкаОпераций</Name><Synonym>{syn('Сводка операций из сервиса')}</Synonym><Comment/>
<InformationRegisterPeriodicity>Nonperiodical</InformationRegisterPeriodicity>
<WriteMode>Independent</WriteMode></Properties>
<ChildObjects>{res}{dims}</ChildObjects></InformationRegister>""")


def constant(out):
    kinds = [("ConstantManager", "Manager"), ("ConstantValueManager", "ValueManager"),
             ("ConstantValueKey", "ValueKey")]
    write(out, "Constants/КаталогОбмена.xml", f"""<Constant uuid="{uid('КаталогОбмена')}">
<InternalInfo>{generated('КаталогОбмена', kinds)}</InternalInfo>
<Properties><Name>КаталогОбмена</Name><Synonym>{syn('Каталог обмена')}</Synonym><Comment/>
<Type>{string(500)}</Type></Properties></Constant>""")


def common_module(out):
    write(out, "CommonModules/ОбменССервисом.xml", f"""<CommonModule uuid="{uid('ОбменССервисом')}"><Properties>
<Name>ОбменССервисом</Name><Synonym>{syn('Обмен с сервисом контроля лимитов')}</Synonym><Comment/>
<Global>false</Global><ClientManagedApplication>false</ClientManagedApplication><Server>true</Server>
<ExternalConnection>false</ExternalConnection><ClientOrdinaryApplication>false</ClientOrdinaryApplication>
<ServerCall>true</ServerCall><Privileged>false</Privileged><ReturnValuesReuse>DontUse</ReturnValuesReuse>
</Properties></CommonModule>""")
    module(out, "CommonModules/ОбменССервисом/Ext/Module.bsl", "ОбменССервисом.bsl")


def command(out, name, title, tip, src):
    write(out, f"CommonCommands/{name}.xml", f"""<CommonCommand uuid="{uid(name)}"><Properties>
<Name>{name}</Name><Synonym>{syn(title)}</Synonym><Comment/>
<Group>ActionsPanelTools</Group><Representation>Auto</Representation><ToolTip>{syn(tip)}</ToolTip>
<IncludeHelpInContents>false</IncludeHelpInContents><CommandParameterType/>
<ParameterUseMode>Single</ParameterUseMode><ModifiesData>true</ModifiesData>
<OnMainServerUnavalableBehavior>Auto</OnMainServerUnavalableBehavior></Properties></CommonCommand>""")
    module(out, f"CommonCommands/{name}/Ext/CommandModule.bsl", src)


def subsystem(out):
    content = "".join(f"<xr:Item>{x}</xr:Item>" for x in (
        "Catalog.Клиенты", "InformationRegister.СводкаОпераций",
        "CommonCommand.ВыгрузитьКлиентов", "CommonCommand.ЗагрузитьСводку"))
    write(out, "Subsystems/Лимиты.xml", f"""<Subsystem uuid="{uid('Лимиты')}"><Properties>
<Name>Лимиты</Name><Synonym>{syn('Лимиты клиентов')}</Synonym><Comment/>
<IncludeHelpInContents>true</IncludeHelpInContents><IncludeInCommandInterface>true</IncludeInCommandInterface>
<UseOneCommand>false</UseOneCommand><Explanation/><Picture/><Content>{content}</Content></Properties>
<ChildObjects/></Subsystem>""")


def configuration(out, base):
    text = (base / "Configuration.xml").read_text(encoding="utf-8-sig")
    text = text.replace("<Name>Конфигурация</Name>", "<Name>ЛимитыКлиентов</Name>")
    text = text.replace("<Synonym/>", f"<Synonym>{syn('Лимиты клиентов (учебная)')}</Synonym>", 1)
    children = ("<Language>Русский</Language><Subsystem>Лимиты</Subsystem><CommonModule>ОбменССервисом</CommonModule>"
                "<CommonCommand>ВыгрузитьКлиентов</CommonCommand><CommonCommand>ЗагрузитьСводку</CommonCommand>"
                "<Constant>КаталогОбмена</Constant><Catalog>Клиенты</Catalog>"
                "<InformationRegister>СводкаОпераций</InformationRegister>")
    text = text.replace("<Language>Русский</Language>", children)
    (out / "Configuration.xml").write_text("﻿" + text, encoding="utf-8")
    module(out, "Ext/ManagedApplicationModule.bsl", "МодульУправляемогоПриложения.bsl")


def main(out, base):
    out, base = Path(out), Path(base)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copytree(base / "Languages", out / "Languages")
    shutil.copy(base / "ConfigDumpInfo.xml", out / "ConfigDumpInfo.xml")
    catalog(out)
    register(out)
    constant(out)
    common_module(out)
    command(out, "ВыгрузитьКлиентов", "Выгрузить клиентов в сервис",
            "Записать справочник клиентов в spravochnik_klientov.csv", "КомандаВыгрузитьКлиентов.bsl")
    command(out, "ЗагрузитьСводку", "Загрузить сводку из сервиса",
            "Прочитать svodka_dlya_1c.csv в регистр «Сводка операций»", "КомандаЗагрузитьСводку.bsl")
    subsystem(out)
    configuration(out, base)
    print("выгрузка конфигурации:", out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
