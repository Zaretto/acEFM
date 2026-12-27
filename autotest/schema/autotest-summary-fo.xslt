<?xml version="1.0" encoding="UTF-8"?>
<!--
  autotest-summary-fo.xslt
  Transforms <autotest-summary> XML into XSL-FO for Apache FOP rendering.
  Produces A4 portrait PDF with suite-level summary tables.
-->
<xsl:stylesheet version="1.0"
    xmlns:xsl="http://www.w3.org/1999/XSL/Transform"
    xmlns:fo="http://www.w3.org/1999/XSL/Format"
    xmlns:at="urn:aviastorm:autotest-results:1.0">

  <xsl:output method="xml" indent="yes"/>

  <!-- Colour constants -->
  <xsl:variable name="navy">#1B3A5C</xsl:variable>
  <xsl:variable name="green">#1A7A1A</xsl:variable>
  <xsl:variable name="red">#CC0000</xsl:variable>
  <xsl:variable name="light-grey">#F0F0F0</xsl:variable>
  <xsl:variable name="mid-grey">#E0E0E0</xsl:variable>

  <xsl:template match="/at:autotest-summary">
    <fo:root>
      <fo:layout-master-set>
        <fo:simple-page-master master-name="A4-portrait"
            page-width="210mm" page-height="297mm"
            margin-top="15mm" margin-bottom="15mm"
            margin-left="15mm" margin-right="15mm">
          <fo:region-body margin-top="12mm" margin-bottom="12mm"/>
          <fo:region-before extent="10mm"/>
          <fo:region-after extent="10mm"/>
        </fo:simple-page-master>
      </fo:layout-master-set>

      <fo:page-sequence master-reference="A4-portrait"
                        font-family="Helvetica, Arial, sans-serif"
                        font-size="8pt">
        <!-- Header -->
        <fo:static-content flow-name="xsl-region-before">
          <fo:block font-size="7pt" color="#666666">
            <fo:inline>Validation Summary</fo:inline>
            <fo:leader leader-pattern="space"/>
            <fo:inline font-style="italic">
              <xsl:value-of select="at:metadata/at:aircraft"/>
            </fo:inline>
          </fo:block>
        </fo:static-content>

        <!-- Footer -->
        <fo:static-content flow-name="xsl-region-after">
          <fo:block text-align="center" font-size="7pt" color="#666666">
            Page <fo:page-number/> of <fo:page-number-citation ref-id="last-page"/>
          </fo:block>
        </fo:static-content>

        <!-- Body -->
        <fo:flow flow-name="xsl-region-body">
          <!-- Title banner -->
          <xsl:choose>
            <xsl:when test="at:metadata/at:company or at:metadata/at:logo">
              <fo:table table-layout="fixed" width="100%" background-color="{$navy}"
                        margin-bottom="2mm">
                <xsl:choose>
                  <xsl:when test="at:metadata/at:logo">
                    <fo:table-column column-width="20mm"/>
                    <fo:table-column column-width="proportional-column-width(1)"/>
                  </xsl:when>
                  <xsl:otherwise>
                    <fo:table-column column-width="proportional-column-width(1)"/>
                  </xsl:otherwise>
                </xsl:choose>
                <fo:table-body>
                  <fo:table-row>
                    <xsl:if test="at:metadata/at:logo">
                      <fo:table-cell number-rows-spanned="2" padding="4pt"
                                     display-align="center">
                        <fo:block>
                          <fo:external-graphic content-height="12mm" scaling="uniform">
                            <xsl:attribute name="src">
                              <xsl:value-of select="at:metadata/at:logo"/>
                            </xsl:attribute>
                          </fo:external-graphic>
                        </fo:block>
                      </fo:table-cell>
                    </xsl:if>
                    <fo:table-cell padding="6pt 10pt 2pt">
                      <fo:block color="white" font-size="11pt" font-weight="bold"
                                letter-spacing="0.5pt">
                        <xsl:value-of select="at:metadata/at:company"/>
                      </fo:block>
                    </fo:table-cell>
                  </fo:table-row>
                  <fo:table-row>
                    <fo:table-cell padding="2pt 10pt 6pt">
                      <fo:block color="white" font-size="14pt" font-weight="bold"
                                letter-spacing="0.5pt">
                        VALIDATION SUMMARY
                      </fo:block>
                    </fo:table-cell>
                  </fo:table-row>
                </fo:table-body>
              </fo:table>
            </xsl:when>
            <xsl:otherwise>
              <fo:block background-color="{$navy}" color="white"
                        font-size="14pt" font-weight="bold"
                        padding="6pt 10pt" margin-bottom="2mm"
                        text-align="center">
                VALIDATION SUMMARY
              </fo:block>
            </xsl:otherwise>
          </xsl:choose>

          <fo:block text-align="center" font-size="11pt" margin-bottom="1mm">
            <xsl:value-of select="at:metadata/at:aircraft"/>
          </fo:block>
          <fo:block text-align="center" font-size="9pt" color="#666666"
                    margin-bottom="4mm">
            <xsl:value-of select="at:metadata/at:date"/>
          </fo:block>

          <!-- Overall summary -->
          <fo:table table-layout="fixed" width="50%" border="0.5pt solid {$navy}"
                    margin-bottom="4mm" start-indent="25%">
            <fo:table-column column-width="25%"/>
            <fo:table-column column-width="25%"/>
            <fo:table-column column-width="25%"/>
            <fo:table-column column-width="25%"/>
            <fo:table-header>
              <fo:table-row background-color="{$navy}" color="white">
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Passed</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Failed</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Errors</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Total</fo:block></fo:table-cell>
              </fo:table-row>
            </fo:table-header>
            <fo:table-body>
              <fo:table-row>
                <fo:table-cell padding="3pt"><fo:block color="{$green}" font-weight="bold"><xsl:value-of select="at:summary/@passed"/></fo:block></fo:table-cell>
                <fo:table-cell padding="3pt">
                  <fo:block font-weight="bold">
                    <xsl:attribute name="color">
                      <xsl:choose>
                        <xsl:when test="at:summary/@failed &gt; 0"><xsl:value-of select="$red"/></xsl:when>
                        <xsl:otherwise><xsl:value-of select="$green"/></xsl:otherwise>
                      </xsl:choose>
                    </xsl:attribute>
                    <xsl:value-of select="at:summary/@failed"/>
                  </fo:block>
                </fo:table-cell>
                <fo:table-cell padding="3pt">
                  <fo:block font-weight="bold">
                    <xsl:attribute name="color">
                      <xsl:choose>
                        <xsl:when test="at:summary/@errors &gt; 0"><xsl:value-of select="$red"/></xsl:when>
                        <xsl:otherwise>#333333</xsl:otherwise>
                      </xsl:choose>
                    </xsl:attribute>
                    <xsl:value-of select="at:summary/@errors"/>
                  </fo:block>
                </fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold"><xsl:value-of select="at:summary/@total"/></fo:block></fo:table-cell>
              </fo:table-row>
            </fo:table-body>
          </fo:table>

          <!-- Test Groups -->
          <fo:block font-size="10pt" font-weight="bold" color="{$navy}"
                    margin-top="4mm" margin-bottom="2mm">
            Test Groups
          </fo:block>
          <fo:table table-layout="fixed" width="100%" border="0.5pt solid {$navy}"
                    margin-bottom="4mm">
            <fo:table-column column-width="20%"/>
            <fo:table-column column-width="25%"/>
            <fo:table-column column-width="25%"/>
            <fo:table-column column-width="10%"/>
            <fo:table-column column-width="10%"/>
            <fo:table-column column-width="10%"/>
            <fo:table-header>
              <fo:table-row background-color="{$navy}" color="white">
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Group</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Document No.</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Report</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Tests</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Passed</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Failed</fo:block></fo:table-cell>
              </fo:table-row>
            </fo:table-header>
            <fo:table-body>
              <xsl:for-each select="at:groups/at:group">
                <fo:table-row>
                  <xsl:if test="position() mod 2 = 0">
                    <xsl:attribute name="background-color"><xsl:value-of select="$light-grey"/></xsl:attribute>
                  </xsl:if>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block font-weight="bold"><xsl:value-of select="@name"/></fo:block>
                  </fo:table-cell>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block><xsl:value-of select="@document-number"/></fo:block>
                  </fo:table-cell>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block font-size="7pt"><xsl:value-of select="@report"/></fo:block>
                  </fo:table-cell>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block><xsl:value-of select="@tests"/></fo:block>
                  </fo:table-cell>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block color="{$green}"><xsl:value-of select="@passed"/></fo:block>
                  </fo:table-cell>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block>
                      <xsl:attribute name="color">
                        <xsl:choose>
                          <xsl:when test="@failed &gt; 0"><xsl:value-of select="$red"/></xsl:when>
                          <xsl:otherwise><xsl:value-of select="$green"/></xsl:otherwise>
                        </xsl:choose>
                      </xsl:attribute>
                      <xsl:value-of select="@failed"/>
                    </fo:block>
                  </fo:table-cell>
                </fo:table-row>
              </xsl:for-each>
            </fo:table-body>
          </fo:table>

          <!-- All Tests -->
          <fo:block font-size="10pt" font-weight="bold" color="{$navy}"
                    margin-top="4mm" margin-bottom="2mm">
            All Tests
          </fo:block>
          <fo:table table-layout="fixed" width="100%" border="0.5pt solid {$navy}"
                    margin-bottom="4mm">
            <fo:table-column column-width="30%"/>
            <fo:table-column column-width="25%"/>
            <fo:table-column column-width="15%"/>
            <fo:table-column column-width="30%"/>
            <fo:table-header>
              <fo:table-row background-color="{$navy}" color="white">
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Test</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Group</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Status</fo:block></fo:table-cell>
                <fo:table-cell padding="3pt"><fo:block font-weight="bold">Properties</fo:block></fo:table-cell>
              </fo:table-row>
            </fo:table-header>
            <fo:table-body>
              <xsl:for-each select="at:tests/at:test">
                <fo:table-row>
                  <xsl:if test="position() mod 2 = 0">
                    <xsl:attribute name="background-color"><xsl:value-of select="$light-grey"/></xsl:attribute>
                  </xsl:if>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block font-size="7pt"><xsl:value-of select="@name"/></fo:block>
                  </fo:table-cell>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block><xsl:value-of select="@group"/></fo:block>
                  </fo:table-cell>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block font-weight="bold">
                      <xsl:attribute name="color">
                        <xsl:choose>
                          <xsl:when test="@status = 'pass'"><xsl:value-of select="$green"/></xsl:when>
                          <xsl:when test="@status = 'fail'"><xsl:value-of select="$red"/></xsl:when>
                          <xsl:when test="@status = 'error'"><xsl:value-of select="$red"/></xsl:when>
                          <xsl:otherwise>#666666</xsl:otherwise>
                        </xsl:choose>
                      </xsl:attribute>
                      <xsl:value-of select="translate(@status,
                        'abcdefghijklmnopqrstuvwxyz','ABCDEFGHIJKLMNOPQRSTUVWXYZ')"/>
                    </fo:block>
                  </fo:table-cell>
                  <fo:table-cell padding="2pt" border="0.5pt solid {$mid-grey}">
                    <fo:block><xsl:value-of select="@properties"/></fo:block>
                  </fo:table-cell>
                </fo:table-row>
              </xsl:for-each>
            </fo:table-body>
          </fo:table>

          <fo:block id="last-page"/>
        </fo:flow>
      </fo:page-sequence>
    </fo:root>
  </xsl:template>

</xsl:stylesheet>
