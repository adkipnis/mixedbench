# lme4.R fits a mixed model's formula as written by lme4 and computes its variance components,
# or builds the design lme4 fits.
#
# Usage: Rscript lme4.R fit|design <dir>
# <dir> holds what Python hands over:
#   table.csv    the table
#   input.json   the formula, the family, the seconds after which a fit stops,
#                each categorical column's levels in order and the ordered ones,
#                and the file of the rows a fit predicts, if any
#   predicted.csv  the rows a fit predicts, with the table's columns
# lme4.R prints sessionInfo() first. Then it writes output.json back into <dir>, with lme4's
# version and per mode:
#   fit     how the fit ended, its seconds, warnings or error and observations,
#           the warnings or error of a Poisson's null model, prefixed `null model:`,
#           the fixed effects with their Wald standard errors,
#           per random term its factor, columns, variances and correlations, sigma,
#           per factor the random variance, the fixed predictor's variance,
#           the sd and the largest absolute value of the linear predictor,
#           and the distribution variance; with predicted rows, each one's linear predictor and mean
#           and per random term each column's conditional mode and sd for their groups
#   design  the rows lme4 keeps, y as the fit reads it, X and its column names,
#           the offset, and per factor its name, terms, levels, Z and each row's level
#
# pipeline:
# ---------
# <dir>
# -> the table, its categorical columns coded     readTable
# fit:
# -> lme4's fit of the formula, within the limit  fitWithin, callLme4
# -> its estimates and variance components        describeFit
# -> the predicted rows' predictions and modes     describePredicted, describeModes
# -> the distribution variance                    distributionVariance
# -> how it ended                                 fitWithin
# design:
# -> lme4's design of the formula                 callLme4
# -> its rows, y, X, offset and factors           describeDesign
# both modes:
# -> output.json, with lme4's version             main

suppressPackageStartupMessages(library(lme4))

# =====================================================================================
# the families, and the description of a fit that ended without one
# =====================================================================================

FAMILY <- list(bernoulli = binomial(), poisson = poisson())

UNFITTED <- list(
  n_obs = NA, fixed = setNames(list(), character()), terms = list(), sigma = NA,
  variances = setNames(list(), character()), sigma2_fixed = NA, sd_eta = NA, max_abs_eta = NA
)

# =====================================================================================
# the steps
# =====================================================================================

# a categorical column is read as text, then coded by its levels;
# a value that is no level would be lost as a missing value
readTable <- function(file, input) {
  columns <- names(input$levels)
  classes <- setNames(rep("character", length(columns)), columns)
  table <- read.csv(file, check.names = FALSE, colClasses = classes, na.strings = "")
  for (column in columns) {
    levels <- unlist(input$levels[[column]])
    coded <- factor(table[[column]], levels = levels, ordered = column %in% unlist(input$ordered))
    stopifnot(identical(is.na(coded), is.na(table[[column]])))
    table[[column]] <- coded
  }
  table
}

# the fit and its description within the time limit, its warnings kept, and how it ended:
# the worst of ok, singular, warning, timeout and error
fitWithin <- function(table, predicted, input) {
  start <- Sys.time()
  # within this call: set at the script's top level, the limit would end with its own line
  setTimeLimit(elapsed = input$timeout, transient = TRUE)
  on.exit(setTimeLimit())
  fitted <- withConditions({
    model <- suppressMessages(callLme4(table, input, lmer, glmer))
    list(
      model = model, described = describeFit(model, input$family), singular = isSingular(model),
      predicted = describePredicted(model, predicted)
    )
  })
  described <- c(UNFITTED, sigma2_distribution = NA)
  distribution <- list(warnings = character(), error = character())
  if (length(fitted$error) == 0) {
    # apart from the fit: a Poisson's null model may warn or fail where the fit does not
    distribution <- withConditions(distributionVariance(fitted$value$model, table, input$family))
    sigma2 <- if (length(distribution$error) > 0) NA else distribution$value
    described <- c(fitted$value$described, sigma2_distribution = sigma2)
    described <- c(described, fitted$value$predicted)  # NULL adds nothing
  }
  seconds <- as.numeric(Sys.time() - start, units = "secs")
  status <- "ok"
  if (isTRUE(fitted$value$singular)) status <- "singular"
  if (length(fitted$warnings) > 0) status <- "warning"
  if (length(fitted$error) > 0) status <- if (seconds >= input$timeout) "timeout" else "error"
  null <- sprintf("null model: %s", c(distribution$warnings, distribution$error))
  messages <- c(fitted$warnings, fitted$error, null)
  # one line, for a cell of a table: a parse error points at the formula over three
  message <- gsub("\\s*\n\\s*", " ", paste(messages, collapse = "; "))
  c(list(status = status, seconds = seconds, message = message), described)
}

# the value of expr, its warnings kept and its error caught
withConditions <- function(expr) {
  warnings <- character()
  error <- character()
  value <- withCallingHandlers(
    tryCatch(expr, error = function(e) {
      error <<- conditionMessage(e)
      NULL
    }),
    warning = function(w) {
      # once per message: a fit can repeat one warning a hundred thousand times
      if (!(conditionMessage(w) %in% warnings)) warnings <<- c(warnings, conditionMessage(w))
      invokeRestart("muffleWarning")
    }
  )
  list(value = value, warnings = warnings, error = error)
}

# the formula through a pair of lme4's functions, the linear one for the gaussian family:
# lmer and glmer fit it, lFormula and glFormula parse it with their checks and the rows they drop
callLme4 <- function(table, input, linear, generalized) {
  formula <- as.formula(input$formula)
  table <- codeResponse(table, formula)
  if (input$family == "gaussian") {
    return(linear(formula, data = table))
  }
  generalized(formula, data = table, family = FAMILY[[input$family]])
}

# glmer takes a text response only as a factor; other text stays text, which `==` compares
codeResponse <- function(table, formula) {
  for (column in intersect(all.vars(formula[[2]]), names(table))) {
    if (is.character(table[[column]])) table[[column]] <- factor(table[[column]])
  }
  table
}

describeFit <- function(model, family) {
  estimates <- fixef(model)
  errors <- sqrt(diag(as.matrix(vcov(model))))
  fixed <- setNames(list(), character())  # named, so that no fixed effect writes `{}`
  for (name in names(estimates)) {
    fixed[[name]] <- c(estimates[[name]], errors[[name]])
  }
  eta <- predict(model, type = "link")  # with the random effects and the offset
  list(
    n_obs = nobs(model), fixed = fixed, terms = describeTerms(model),
    sigma = if (family == "gaussian") sigma(model) else NA,
    variances = randomVariances(model),
    sigma2_fixed = var(as.vector(getME(model, "X") %*% estimates)),
    sd_eta = sd(eta), max_abs_eta = max(abs(eta))
  )
}

# each predicted row's linear predictor and mean, and the conditional modes of their groups;
# the fit draws a group it never saw from the population, with an effect of 0 and the term's sd
describePredicted <- function(model, predicted) {
  if (is.null(predicted)) {
    return(NULL)
  }
  eta <- predict(model, newdata = predicted, allow.new.levels = TRUE, type = "link")
  mu <- predict(model, newdata = predicted, allow.new.levels = TRUE, type = "response")
  list(
    predictions = data.frame(eta = unname(eta), mu = unname(mu)),
    modes = describeModes(model, predicted)
  )
}

# per random term, each column's conditional mode and sd for the groups of the predicted rows,
# in the order they name them
describeModes <- function(model, predicted) {
  fitted <- as.data.frame(ranef(model, condVar = TRUE))  # per factor, column and seen group
  terms <- model@cnms  # per random term, its factor (the name) and its columns
  covariances <- VarCorr(model)  # per term, in the order of cnms
  modes <- list()
  for (i in seq_along(terms)) {
    factor <- names(terms)[i]
    stopifnot(factor %in% names(predicted))  # a column, not lme4's `herd:region`
    groups <- unique(as.character(predicted[[factor]]))
    for (column in terms[[i]]) {
      own <- fitted[fitted$grpvar == factor & fitted$term == column, ]
      at <- match(groups, as.character(own$grp))
      unseen <- is.na(at)
      modes[[length(modes) + 1]] <- data.frame(
        factor = factor, group = groups, column = column,
        mode = ifelse(unseen, 0, own$condval[at]),
        sd = ifelse(unseen, sqrt(covariances[[i]][column, column]), own$condsd[at])
      )
    }
  }
  do.call(rbind, modes)
}

describeTerms <- function(model) {
  terms <- model@cnms  # per random term, its factor (the name) and its columns
  covariances <- VarCorr(model)  # per term, in the order of cnms
  described <- list()
  for (i in seq_along(terms)) {
    covariance <- covariances[[i]]
    stopifnot(identical(rownames(covariance), terms[[i]]))
    described[[i]] <- list(
      factor = names(terms)[i], columns = I(terms[[i]]),
      variances = I(unname(diag(covariance))),
      correlations = unname(attr(covariance, "correlation"))
    )
  }
  described
}

# Johnson (2014): per factor, its terms' variance on the linear predictor, averaged over rows.
# A term's columns per row are read off Z, in the order lme4 fits the terms:
# mmList orders them by the columns as loaded, where an integer `a:b` is a sequence, not a factor
randomVariances <- function(model) {
  factors <- names(model@cnms)
  covariances <- VarCorr(model)  # per term, in the order of cnms
  zt <- getME(model, "Zt")  # Z's transpose: per term in turn, per level its columns
  starts <- getME(model, "Gp")  # where each term's rows start in zt
  variances <- list()
  for (i in seq_along(factors)) {
    block <- zt[(starts[i] + 1):starts[i + 1], , drop = FALSE]
    z <- termColumns(block, length(model@cnms[[i]]))
    v <- mean(rowSums((z %*% covariances[[i]]) * z))
    factor <- factors[i]
    variances[[factor]] <- if (is.null(variances[[factor]])) v else variances[[factor]] + v
  }
  variances
}

# a term's columns per row, read off its block of Z's transpose, which holds per level its columns:
# a row lies in one level, so the sum over levels leaves the row's own columns
termColumns <- function(zt, columns) {
  levels <- nrow(zt) / columns
  as.matrix(t(zt) %*% kronecker(matrix(1, levels, 1), diag(columns)))
}

# Nakagawa, Johnson and Schielzeth (2017): the variance the family adds on the link scale.
# The Poisson's lognormal approximation takes λ = exp(β₀ + σ²₀ / 2) from the model of the same rows
# with an intercept and the same random effects, σ²₀ the sum of its random-intercept variances,
# as performance computes it: its random slopes have no fixed column to vary with.
distributionVariance <- function(model, table, family) {
  if (family == "gaussian") {
    return(0)
  }
  if (family == "bernoulli") {
    return(pi^2 / 3)
  }
  rows <- table[rownames(model.frame(model)), , drop = FALSE]
  null <- glmer(nullFormula(model), data = rows, family = poisson())
  interceptVariance <- function(covariance) {
    if (!("(Intercept)" %in% rownames(covariance))) {
      return(0)  # a term of slopes alone
    }
    covariance["(Intercept)", "(Intercept)"]
  }
  intercepts <- vapply(VarCorr(null), interceptVariance, numeric(1))
  lambda <- exp(fixef(null)[["(Intercept)"]] + sum(intercepts) / 2)
  log1p(1 / lambda)
}

# the response, an intercept, the random terms and the offsets of the model's formula
nullFormula <- function(model) {
  formula <- formula(model)
  bracket <- function(bar) paste0("(", deparse1(bar), ")")
  bars <- vapply(reformulas::findbars(formula), bracket, character(1))
  fixed <- terms(reformulas::nobars(formula))
  variables <- as.list(attr(fixed, "variables"))[-1]  # the response first
  offsets <- vapply(variables[attr(fixed, "offset")], deparse1, character(1))
  reformulate(c("1", bars, offsets), response = formula[[2]])
}

describeDesign <- function(built) {
  y <- model.response(built$fr)
  if (is.factor(y)) y <- as.numeric(y != levels(y)[1])  # as glmer reads it: first level 0, others 1
  offset <- model.offset(built$fr)
  if (is.null(offset)) offset <- rep(0, nrow(built$fr))
  list(
    rows = as.integer(rownames(built$fr)),
    y = unname(y),
    columns = I(as.character(colnames(built$X))),  # character(0) for `0 + (1 | g)`
    X = matrix(built$X, nrow(built$X)),
    offset = unname(offset),
    factors = describeFactors(built$reTrms)
  )
}

# lme4 splits `(1 + x || g)` into two terms of g, so a factor's Z holds its terms' side by side
describeFactors <- function(reTrms) {
  assign <- attr(reTrms$flist, "assign")  # each term's factor
  factors <- list()
  for (k in seq_along(reTrms$flist)) {
    terms <- which(assign == k)
    z <- NULL
    for (i in terms) {
      z <- cbind(z, termColumns(reTrms$Ztlist[[i]], length(reTrms$cnms[[i]])))
    }
    factors[[k]] <- list(
      name = names(reTrms$flist)[k], terms = lapply(unname(reTrms$cnms[terms]), I),
      levels = I(levels(reTrms$flist[[k]])), Z = unname(z),
      codes = as.integer(reTrms$flist[[k]])
    )
  }
  factors
}

# =====================================================================================
# main
# =====================================================================================

# first, so that R.log names the R and lme4 versions
print(sessionInfo())
args <- commandArgs(trailingOnly = TRUE)
mode <- args[[1]]
dir <- args[[2]]
input <- jsonlite::read_json(file.path(dir, "input.json"))
table <- readTable(file.path(dir, "table.csv"), input)
if (mode == "fit") {
  predicted <- NULL
  if (!is.null(input$predicted)) predicted <- readTable(file.path(dir, input$predicted), input)
  output <- fitWithin(table, predicted, input)
} else {
  output <- describeDesign(callLme4(table, input, lFormula, glFormula))
}
output$lme4 <- as.character(packageVersion("lme4"))
jsonlite::write_json(
  output, file.path(dir, "output.json"), auto_unbox = TRUE, digits = NA, na = "null"
)
