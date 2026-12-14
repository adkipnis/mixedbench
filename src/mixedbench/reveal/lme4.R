# lme4.R fits every reveal fit of one batch by lme4, in one R session.
#
# Usage: Rscript lme4.R <dir>
# <dir> holds what Python hands over:
#   table.csv    the batch's aliased table (`revealed`): y, x1, ..., g1, ..., row, held, test, ranks
#   input.json   the formula, the family, the fits as (level, replication) pairs, the seconds per fit
# Each fit sees the rows outside the batch and the held rows ranked below its level.
# lme4.R writes back into <dir>:
#   fits.csv         per fit: status, seconds, message, rows seen, sigma, the first factor's
#                    intercept variance
#   predictions.csv  per fit and predicted row: the linear predictor and the mean, with the
#                    random effects (a group the fit did not see takes 0); level 0 predicts every
#                    held row, the others the test rows
#   groups.csv       per fit and held group of the first factor: its rows seen, its conditional
#                    mode (BLUP) of the intercept and that mode's conditional sd; a group the fit
#                    did not see has mode 0 and sd the intercept's sd
#
# pipeline:
# ---------
# <dir> -> the table, once                         readInput
# per fit:
# -> its rows -> lmer or glmer, within the limit   fitOne
# -> predictions and the held groups' modes        describeOne
# -> the three files                               main

suppressPackageStartupMessages(library(lme4))

FAMILY <- list(bernoulli = binomial(), poisson = poisson())

seenRows <- function(table, level, replication) {
  rank <- table[[paste0("rank_", replication)]]
  !table$held | (rank >= 0 & rank < level)
}

fitOne <- function(rows, input) {
  formula <- as.formula(input$formula)
  setTimeLimit(elapsed = input$timeout, transient = TRUE)
  on.exit(setTimeLimit())
  warnings <- character()
  model <- withCallingHandlers(
    tryCatch(
      suppressMessages(
        if (input$family == "gaussian") lmer(formula, data = rows)
        else glmer(formula, data = rows, family = FAMILY[[input$family]])
      ),
      error = function(e) structure(conditionMessage(e), class = "failed")
    ),
    warning = function(w) {
      if (!(conditionMessage(w) %in% warnings)) warnings <<- c(warnings, conditionMessage(w))
      invokeRestart("muffleWarning")
    }
  )
  list(model = model, warnings = warnings)
}

interceptVariance <- function(model, g) {
  covariance <- VarCorr(model)[[g]]
  covariance["(Intercept)", "(Intercept)"]
}

describeOne <- function(model, table, rows, level, replication, g) {
  predicted <- if (level == 0) table[table$held, ] else table[table$held & table$test, ]
  eta <- predict(model, newdata = predicted, re.form = NULL, allow.new.levels = TRUE,
                 type = "link")
  mu <- predict(model, newdata = predicted, re.form = NULL, allow.new.levels = TRUE,
                type = "response")
  predictions <- data.frame(level = level, replication = replication, row = predicted$row,
                            eta = unname(eta), mu = unname(mu))
  tau2 <- interceptVariance(model, g)
  modes <- ranef(model, condVar = TRUE)[[g]]
  sds <- sqrt(attr(modes, "postVar")[1, 1, ])
  held <- sort(unique(as.character(table[[g]][table$held])))
  seen <- table(factor(as.character(rows[[g]]), levels = held))
  position <- match(held, rownames(modes))
  effect <- ifelse(is.na(position), 0, modes[position, "(Intercept)"])
  effect_sd <- ifelse(is.na(position), sqrt(tau2), sds[position])
  groups <- data.frame(level = level, replication = replication, group = held,
                       n_seen = as.integer(seen[held]), effect = effect, effect_sd = effect_sd)
  list(predictions = predictions, groups = groups, tau2 = tau2)
}

print(sessionInfo())
dir <- commandArgs(trailingOnly = TRUE)[[1]]
input <- jsonlite::read_json(file.path(dir, "input.json"))
table <- read.csv(file.path(dir, "table.csv"), check.names = FALSE)
factors <- unlist(input$factors)
for (g in factors) table[[g]] <- factor(as.character(table[[g]]))
g <- factors[[1]]
table$held <- as.logical(table$held)
table$test <- as.logical(table$test)
fits <- list(); predictions <- list(); groups <- list()
for (pair in input$fits) {
  level <- pair[[1]]; replication <- pair[[2]]
  rows <- droplevels(table[seenRows(table, level, replication) & !table$test, ])
  start <- Sys.time()
  fitted <- fitOne(rows, input)
  seconds <- as.numeric(Sys.time() - start, units = "secs")
  status <- "ok"; sigma <- NA; tau2 <- NA
  message <- paste(fitted$warnings, collapse = "; ")
  if (inherits(fitted$model, "failed")) {
    status <- if (seconds >= input$timeout) "timeout" else "error"
    message <- paste(c(fitted$warnings, unclass(fitted$model)), collapse = "; ")
  } else {
    if (isSingular(fitted$model)) status <- "singular"
    if (length(fitted$warnings) > 0) status <- "warning"
    described <- describeOne(fitted$model, table, rows, level, replication, g)
    predictions[[length(predictions) + 1]] <- described$predictions
    groups[[length(groups) + 1]] <- described$groups
    tau2 <- described$tau2
    if (input$family == "gaussian") sigma <- sigma(fitted$model)
  }
  fits[[length(fits) + 1]] <- data.frame(
    level = level, replication = replication, status = status, seconds = seconds,
    message = gsub("\\s*\n\\s*", " ", message), n_seen = nrow(rows), sigma = sigma, tau2 = tau2
  )
  cat(sprintf("fit level %d replication %d: %s in %.1fs\n", level, replication, status, seconds))
  # each fit's rows as it ends, so a job stopped mid-batch keeps the fits it finished
  write.csv(do.call(rbind, fits), file.path(dir, "fits.csv"), row.names = FALSE)
  if (length(predictions) > 0) {
    write.csv(do.call(rbind, predictions), file.path(dir, "predictions.csv"), row.names = FALSE)
    write.csv(do.call(rbind, groups), file.path(dir, "groups.csv"), row.names = FALSE)
  }
}
writeLines(as.character(packageVersion("lme4")), file.path(dir, "lme4.version"))
